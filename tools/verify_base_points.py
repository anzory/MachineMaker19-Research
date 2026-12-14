"""Verify fixed template coordinates of synthetic mesh vertices in the Base frame."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from math import hypot, isfinite
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scan_osd import V2_SIZES
from verify_layout import EXAMPLE, compare, load, stdio_session
from verify_milling_worker import check_image, check_template, split_pose


SLIDE = ((1, 2, 3), (6.25, 2, 3), (1, 8, 3), (1, 2, 10.5))
HEAD = ((-3, 5, 7), (8, 5, 7), (-3, 7.5, 7), (-3, 5, 11))
FACES = ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3))
OLD = (0, -1, 0, 17, 1, 0, 0, -23, 0, 0, 1, 12, 0, 0, 0, 1)
BASE = (1, 0, 0, -5, 0, 0, -1, 6, 0, 1, 0, 9, 0, 0, 0, 1)
TOLERANCE = 1e-8


def tetrahedron(points, matrix=OLD):
    data = bytearray(struct.pack("<101pi", b"OpenGL stream file (version 2.00)", 2))
    data.extend(struct.pack("<B16d", 7, *(matrix[4*r+c] for c in range(4) for r in range(4))))
    data.extend(struct.pack("<Bi", 0, 4))
    for face in FACES:
        a, b, c = (points[i] for i in face)
        u = [x-y for x, y in zip(b, a)]
        v = [x-y for x, y in zip(c, a)]
        n = [u[i-2]*v[i-1] - u[i-1]*v[i-2] for i in range(3)]
        data.extend(struct.pack("<B3f", 2, *(x/hypot(*n) for x in n)))
        for vertex in (a, b, c):
            data.extend(struct.pack("<B3f", 3, *vertex))
    return bytes(data) + b"\x01"


def static_chains(machine):
    """Read only fixed translations from this fixture, ordered from target up to Base."""
    chains = {}

    def visit(node, name, parents):
        chain = list(parents)
        entries = node.findall("Matrix")
        if entries:
            matrix, = entries
            op, = matrix
            if op.tag != "SCType" or op.get("Type") != "TTranslateZ":
                raise ValueError("Unsupported static matrix")
            z = float(op.attrib["DefaultValue"])
            if not isfinite(z):
                raise ValueError("Invalid static translation")
            chain.insert(0, z)
        if name in chains:
            raise ValueError("Duplicate target")
        chains[name] = chain
        for child in node.findall("SCType[@Type='TMachineAxis']"):
            if child.get("ID") in ("AxisX", "AxisY", "AxisZ"):
                visit(child, child.get("ID")[-1], chain)

    schema, = machine.findall("Schema")
    visit(schema, "Base", [])
    if set(chains) != {"Base", "X", "Y", "Z"}:
        raise ValueError("Incomplete target set")
    return chains


def saved_points(data, chain):
    """Use the OSD column vectors directly and add fixed translations after placement."""
    body, _, offset = split_pose(data)
    if offset is None:
        raise ValueError("Expected explicit image matrix")
    columns = struct.unpack_from("<16d", data, offset)
    if columns[3::4] != (0, 0, 0, 1):
        raise ValueError("Invalid homogeneous row")
    points = []
    pos = 105
    while pos < len(body):
        code = body[pos]
        if code == 3:
            u, v, w = struct.unpack_from("<3f", body, pos+1)
            x, y, z = (columns[i]*u + columns[i+4]*v + columns[i+8]*w + columns[i+12] for i in range(3))
            for delta in chain:
                z += delta
            points.append((x, y, z))
        pos += 1 + V2_SIZES[code]
    return points


def compare_points(data, chain, target, points, placement):
    actual = saved_points(data, chain)
    expected = []
    for face in FACES:
        for index in face:
            vector = (*points[index], 1)
            x, y, z = (sum(a*b for a, b in zip(placement[i:i+4], vector)) for i in (0, 4, 8))
            expected.append((x, y, z + (400 if target == "Z" else 0)))
    errors = [abs(a-b) for pair in zip(actual, expected, strict=True) for a, b in zip(*pair)]
    if not all(e <= TOLERANCE for e in errors):
        raise ValueError(f"Static coordinates differ for {target}")
    return max(errors), actual[0]


def check_localization(send, call, doc, job):
    name = "localize_milling_poses"
    tool, = (t for t in send("tools/list", {})["tools"] if t["name"] == name)
    if not tool["annotations"]["readOnlyHint"]:
        raise ValueError("Expected a read-only conversion")
    request = dict(path=str(EXAMPLE / "example.mm.json"), layout=load(EXAMPLE / "layout.json"),
                   basePoses=load(EXAMPLE / "base-poses.json"))

    def check(args, manifest, local):
        by_id = {p["nodeId"]: p for p in local["placements"]}
        rows = [by_id[n["id"]] for n in manifest["nodes"] if n["model"] is not None]
        expected = dict(schema="mm.milling-local-poses/1", template="MillMachine_3d_Z_Tool_YX_Workpiece",
                        poses=dict(units="mm", placements=rows), diagnostics=manifest["diagnostics"],
                        geometryChecked=False, kinematicsChecked=False)
        report = call(name, args)
        compare(expected, report)
        return report["poses"]

    poses = check(request, load(request["path"]), load(EXAMPLE / "poses.json"))
    preview = call("preview_machine_placements", dict(path=request["path"], layout=request["layout"], poses=poses))
    compare(load(EXAMPLE / "placed.json"), preview)

    # Research #1 comment 7693187531. Only the two reassigned targets change local Z.
    swap = deepcopy(request)
    for binding in swap["layout"]["bindings"]:
        binding["target"] = {"X": "Z", "Z": "X", "Y": "Y"}[binding["target"]]
    changed = deepcopy(poses)
    changed["placements"][0]["matrixRowMajor"][11] = -396.25
    changed["placements"][2]["matrixRowMajor"][11] = 401.75
    swapped = check(swap, load(swap["path"]), changed)
    for args, result in ((request, poses), (swap, swapped)):
        targets = {b["nodeId"]: b["target"] for b in args["layout"]["bindings"]}
        original = {p["nodeId"]: p["matrixRowMajor"] for p in args["basePoses"]["placements"]}
        for item in result["placements"]:
            matrix = item["matrixRowMajor"].copy()
            if targets[item["nodeId"]] == "Z":
                matrix[11] += 400
            compare(original[item["nodeId"]], matrix)
    def reflect_y_model(args):
        args["basePoses"]["placements"][0]["matrixRowMajor"][0] = 1

    for code, mutate in (
        ("POSE_FORMAT", lambda r: r.update(basePoses=poses)),
        ("POSE_FRAME", lambda r: r["basePoses"].update(frame="Part")),
        ("POSE_UNITS", lambda r: r["basePoses"].update(units="unknown")),
        ("POSE_SOURCE", lambda r: r["basePoses"]["placements"][0].update(nodeId="/Items/0")),
        ("POSE_DUPLICATE", lambda r: r["basePoses"]["placements"].append(r["basePoses"]["placements"][0])),
        ("POSE_INCOMPLETE", lambda r: r["basePoses"]["placements"].pop()),
        ("POSE_MATRIX", lambda r: r["basePoses"]["placements"][0]["matrixRowMajor"].pop()),
        ("POSE_MATRIX", reflect_y_model),
        ("TEMPLATE_TREE", lambda r: r["layout"]["nodes"][1].update(parent="Base")),
        ("TARGET_REUSED", lambda r: r["layout"]["bindings"][0].update(target="Y")),
    ):
        args = deepcopy(request)
        mutate(args)
        result = send("tools/call", dict(name=name, arguments=args))
        if not result.get("isError") or result["content"][0]["text"].rsplit(": ", 1)[-1] != code:
            raise ValueError(f"Expected {code}")
    request.update(path=job["path"], layout=deepcopy(job["layout"]))
    request["layout"]["bindings"].reverse()
    request["basePoses"]["placements"].append(dict(nodeId="", matrixRowMajor=list(BASE)))
    job["poses"] = check(request, doc, job["poses"])
    print("Base to local poses passed: 3 and 4 occurrences, swapped targets, 96 elements and 10 rejections")


def verify(server, installation, cam_exe, localize=False):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        manifest = root / "case.mm.json"
        doc = load(EXAMPLE / "example.mm.json")
        doc["diagnostics"] = []
        doc["nodes"][0]["model"] = "images/head.osd"
        job = dict(path=str(manifest), layout=load(EXAMPLE / "layout.json"), poses=load(EXAMPLE / "poses.json"))
        job["layout"]["bindings"].append(dict(nodeId="", target="Base"))
        job["poses"]["placements"].insert(0, dict(nodeId="", matrixRowMajor=list(BASE)))
        points = {"images/head.osd": HEAD, "images/slide.osd": SLIDE}
        (root / "images").mkdir()
        originals = {}
        for model in doc["models"]:
            key = model["path"]
            data = tetrahedron(points[key])
            originals[root / key] = data
            model["sha256"] = sha256(data).hexdigest()
        originals[manifest] = json.dumps(doc).encode()
        for path, data in originals.items():
            path.write_bytes(data)
        before = set(root.iterdir())
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam_exe), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=100) as send:
            def call(name, args):
                reply = send("tools/call", dict(name=name, arguments=args))
                text = reply["content"][0]["text"]
                if reply.get("isError"):
                    raise ValueError(text[:160])
                return json.loads(text)

            if localize:
                check_localization(send, call, doc, job)
            for key in points:
                info = call("inspect_osd", dict(path=str(root / key)))
                if info["matrixRowMajor"] != list(OLD) or info["vertices"] != 12:
                    raise ValueError("Unexpected source geometry")
            if not call("check_milling_export", job)["inputsAccepted"] or set(root.iterdir()) != before:
                raise ValueError("Unexpected preflight")
            result = call("create_milling_draft", job)
            xml = Path(result["xml"]).resolve(strict=True)
            if (xml.parent.parent.parent != root or set(root.iterdir()) - before != {xml.parent.parent}
                    or result["imageCount"] != 4 or not result["readBack"]
                    or any(result[k] for k in ("camVerified", "motionChecked", "chChecked"))):
                raise ValueError("Unexpected draft")
            machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
            if (xml.stem != result["id"] or machine.get("ID") != result["id"]
                    or machine.find("GUID").get("DefaultValue") != result["guid"]):
                raise ValueError("Unexpected machine identity")
            check_template(machine, {"Base", "X", "Y", "Z"})
            chains = static_chains(machine)
            models = {n["id"]: n["model"] for n in doc["nodes"]}
            poses = {p["nodeId"]: p["matrixRowMajor"] for p in job["poses"]["placements"]}
            for binding in job["layout"]["bindings"]:
                target, node = binding["target"], binding["nodeId"]
                key, pose = models[node], poses[node]
                image = xml.parent / "Images" / f"{target}.osd"
                data = image.read_bytes()
                error, first = compare_points(data, chains[target], target, points[key], pose)
                check_image(data, split_pose(originals[root / key])[0], pose)
                info = call("inspect_osd", dict(path=str(image)))
                if info["vertices"] != 12 or not all(abs(a-b) <= TOLERANCE
                                                      for a, b in zip(info["matrixRowMajor"], pose, strict=True)):
                    raise ValueError("Unexpected readback")
                print(f"{target}: first={first}, max error={error:.3g} mm")
        if any(path.read_bytes() != data for path, data in originals.items()):
            raise ValueError("Source changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--localize", action="store_true", help="Derive the local placements from base-poses.json")
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in (args.server, args.installation, args.cam_exe)),
           localize=args.localize)
