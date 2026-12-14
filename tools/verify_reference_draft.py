"""Verify new Z/YX reference drafts, image vertices and rejection before output via stdio."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import FACES, TOLERANCE, saved_points
from verify_layout import EXAMPLE, load, stdio_session
from verify_milling_files import verify_inventory
from verify_milling_worker import check_image, split_pose
from verify_nested_layout import EMPTY, POINTS, prepare
from verify_reference_layout import localize, transform, verify_case
from verify_reference_points import ZERO, add, sub, translation
from verify_reference_recheck_mcp import check_draft

WRITE = "create_milling_draft"


def verify_output(root, draft, sample, rows, raw, assembly, bmp):
    xml = Path(draft["xml"]).resolve(strict=True)
    if (xml.parent.parent.parent != root or xml.stem != draft["id"] or draft["imageCount"] != 8
            or not draft["readBack"] or not draft["temporary"]
            or any(draft[k] for k in ("camVerified", "motionChecked", "chChecked"))):
        raise ValueError("Draft metadata")
    return verify_geometry(xml, draft["guid"], sample, rows, raw, assembly, bmp)


def verify_geometry(xml, guid, sample, rows, raw, assembly, bmp):
    m, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    if (m.attrib["ID"] != xml.stem or m.find("GUID").attrib["DefaultValue"] != guid
            or m.find("Image").attrib["DefaultValue"] != "Preview.bmp"
            or m.find("Group").attrib["DefaultValue"] != "Milling"
            or (xml.parent / "Preview.bmp").read_bytes() != bmp):
        raise ValueError("Identity or card changed")
    schema = m.find("Schema")
    parents = {child: node for node in schema.iter() for child in node}

    def child(node, key):
        item, = node.findall(f"SCType[@ID='{key}']")
        return item

    def world(node):
        offset = ZERO
        while node is not None:
            offset = add(offset, translation(node))
            node = parents.get(node)
        return offset

    axes = dict(Base=schema, Y=child(schema, "AxisY"), Z=child(schema, "AxisZ"))
    axes["X"] = child(axes["Y"], "AxisX")
    wrapper = child(axes["X"], "WorkpieceWorkpieceWrapper")
    work, tool = child(wrapper, "Workpiece"), child(axes["Z"], "Tool")
    center = tuple(sample["workpieceBase"])
    if (world(tool) != ZERO or world(work) != center or translation(axes["Y"]) != center
            or any(translation(n) != ZERO for n in (schema, axes["Z"], axes["X"], tool, wrapper, work))
            or len(m.findall("MachineStateParameters/SCType")) != 3):
        raise ValueError("Wrong static frames")
    if set((xml.parent / "Images").iterdir()) != {xml.parent / row["image"] for row in rows}:
        raise ValueError("Image set changed")
    source = {p["nodeId"]: p["matrixRowMajor"] for p in assembly["placements"]}
    face = sample["referencePoints"]["spindleFace"]
    errors = []
    for row in rows:
        node = axes[row["target"]]
        if row["fixedId"]:
            node = child(node, row["fixedId"])
            if translation(node) != ZERO or node.find("ParameterName") is not None:
                raise ValueError("Unexpected Fixed axis")
        if node.find("ImageFile").attrib["DefaultValue"].replace(chr(92), "/") != row["image"]:
            raise ValueError("Image path mismatch")
        saved = (xml.parent / row["image"]).read_bytes()
        model = row["model"]
        if not check_image(saved, split_pose(raw[model])[0], row["matrixRowMajor"]):
            raise ValueError("Missing OSD matrix")
        actual = [add(world(node), p) for p in saved_points(saved, [])]
        if model == EMPTY:
            if node is not axes["X"] or actual or row["status"] != "EMPTY_AXIS":
                raise ValueError("Lost empty X")
            continue
        matrix = source[row["nodeId"]]
        expected = [sub(transform(matrix, POINTS[model][i]), face) for triangle in FACES for i in triangle]
        for a, b in zip(actual, expected, strict=True):
            errors.extend(abs(x-y) for x, y in zip(a, b, strict=True))
    if len(errors) != 252 or not all(error <= TOLERANCE for error in errors):
        raise ValueError("OSD vertices differ in Base")
    print(sample["comment"], "8 images, empty X, 5 Fixed, BMP, 252 coordinates, max error", max(errors))
    return max(errors)


def verify(server, installation, cam):
    job = load(EXAMPLE / "nested-job.json")
    example = load(EXAMPLE / "reference-nested.json")
    assembly = example["assemblyPoses"]
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        manifest, _, raw = prepare(root / "Сборка")
        bmp = (EXAMPLE / "card-selective20/Preview.bmp").read_bytes()
        (manifest.parent / "Preview.bmp").write_bytes(bmp)
        originals = {p: p.read_bytes() for p in manifest.parent.rglob("*") if p.is_file()}
        layout = dict(job["layout"], manifestSha256=sha256(originals[manifest]).hexdigest())
        shared = dict(path=str(manifest), layout=layout)
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=160) as send:
            def call(name, args, error=None):
                before = set(root.iterdir())
                result = send("tools/call", dict(name=name, arguments=args))
                text = result["content"][0]["text"]
                if error and result.get("isError") and text.rsplit(": ", 1)[-1] == error:
                    if set(root.iterdir()) != before:
                        raise ValueError(f"{error} left output")
                    return
                if error or result.get("isError"):
                    raise ValueError(f"{name} expected {error}, got {text[:160]}")
                return json.loads(text)

            preview = call("preview_machine_layout", shared)
            samples = load(EXAMPLE / "reference-points.json")
            for name, table in (("fraction", [-35.123456789, 85.125, 75.88888888888]),
                                ("small", [125, -39.99999, 525]), ("zero", [125, -40, 525])):
                ref = dict(samples[0]["referencePoints"], tableCenter=table)
                samples.append(dict(comment=name, referencePoints=ref, workpieceBase=sub(table, ref["spindleFace"])))
            for index, sample in enumerate(samples):
                if index < 2:
                    _, expected, base = verify_case(preview, job, sample, example)
                else:
                    expected = localize(job["expected"], sample["referencePoints"], assembly)
                args = dict(shared, referencePoints=sample["referencePoints"], assemblyPoses=assembly,
                            fixedNodeIds=job["fixedNodeIds"])
                poses = call("localize_assembly_poses", args)["poses"]
                if poses != expected:
                    raise ValueError("Localization differs from control")
                request = dict(args, poses=dict(poses, placements=poses["placements"][::-1]),
                               card=dict(image="Preview.bmp", sha256=sha256(bmp).hexdigest()), allowEmptyAxes=["X"])
                report = call("check_milling_export", request)
                if not report["inputsAccepted"] or tuple(report["reference"]["axisY"]) != tuple(sample["workpieceBase"]):
                    raise ValueError("Preflight failed")
                if index == 0:
                    for key in ("referencePoints", "assemblyPoses"):
                        call(WRITE, {k: v for k, v in request.items() if k != key}, "REFERENCE_PAIR_REQUIRED")
                        code = "REFERENCE_FORMAT" if key == "referencePoints" else "POSE_FORMAT"
                        call(WRITE, dict(request, **{key: None}), code)
                        dumps = json.dumps
                        wire = '{"units":"mm",' + dumps(args[key])[1:]
                        with patch("verify_exchange.json.dumps", side_effect=lambda obj: dumps(obj).replace('"DUP"', wire)):
                            call(WRITE, dict(request, **{key: "DUP"}), code)
                    call(WRITE, dict(request, assemblyPoses=base), "POSE_FRAME")
                    call(WRITE, dict(request, allowEmptyAxes=[]), "MILLING_INPUT_REJECTED")
                    old = call("localize_milling_poses", dict(shared, basePoses=base,
                                                            fixedNodeIds=job["fixedNodeIds"]))["poses"]
                    call(WRITE, dict(request, poses=old), "REFERENCE_CONFLICT")
                    manifest.write_bytes(originals[manifest] + b" ")
                    try:
                        call(WRITE, dict(request, referencePoints={}), "LAYOUT_MANIFEST_MISMATCH")
                    finally:
                        manifest.write_bytes(originals[manifest])
                for change in ("rotation", "double", "empty"):
                    if index >= 2:
                        break
                    wrong = deepcopy(poses)
                    z = wrong["placements"][2]["matrixRowMajor"]
                    if change == "rotation":
                        z[0], z[1], z[4], z[5] = 1, 0, 0, 1
                    elif change == "double":
                        z[3:12:4] = sub(z[3:12:4], sample["referencePoints"]["spindleFace"])
                    else:
                        wrong["placements"][5]["matrixRowMajor"][3] += 1
                    call(WRITE, dict(request, poses=wrong), "REFERENCE_CONFLICT")
                draft = call(WRITE, request)
                verify_output(root, draft, sample, report["assignments"], raw, assembly, bmp)
                verify_inventory(draft, [a["image"] for a in report["assignments"]], True)
                check_draft(call, Path(draft["xml"]), sample)
        if originals != {p: p.read_bytes() for p in manifest.parent.rglob("*") if p.is_file()}:
            raise ValueError("Input changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("server", "installation", "cam"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
