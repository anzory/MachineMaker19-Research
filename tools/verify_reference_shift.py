"""Show what checking the spindle-to-table vector can and cannot distinguish."""
import argparse
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import saved_points
from verify_fixed_transfer import snapshot
from verify_layout import EXAMPLE, load, stdio_session
from verify_machine_card import bitmap
from verify_milling_files import verify_inventory
from verify_milling_files_mcp import check
from verify_milling_worker import split_pose
from verify_nested_layout import prepare
from verify_reference_draft import verify_output
from verify_reference_layout import localize
from verify_reference_points import ZERO, add, sub
from verify_reference_recheck import axis_y, compare_axis_y
from verify_reference_recheck_mcp import TOOL, check_report
from verify_step_fixed_pin import call

SHIFT = (10, -20, 30)
OFFSET = (-160, 125, -450)


def translate(assembly, vector):
    out = deepcopy(assembly)
    for row in out["placements"]:
        matrix = row["matrixRowMajor"]
        matrix[3:12:4] = add(matrix[3:12:4], vector)
    return out


def compare_outputs(send, routes, outputs):
    (a, saved), (b, _), (c, _) = outputs
    paths = sorted(r["image"] for r in routes)
    if len(set(paths)) != 8 or "Images/X.osd" not in paths or len({a.name, b.name, c.name}) != 3:
        raise ValueError("Expected distinct drafts with eight images")
    for xml, inventory in outputs:
        check(send, xml.parent, inventory, dict(matches=True, missing=[], changed=[], extra=[]))
    for xml, changed in ((b, paths), (c, [])):
        check(send, xml.parent, saved, dict(matches=False, missing=[a.name], changed=changed, extra=[xml.name]))
    count = 0
    for route in routes:
        key = route["image"]
        initial, displaced, restored = [(p.parent / key).read_bytes() for p in (a, b, c)]
        if initial != restored:
            raise ValueError("Common frame translation changed the final OSD")
        body, matrix, start = split_pose(initial)
        other, moved, position = split_pose(displaced)
        if body != other or start is None or start != position or matrix is None:
            raise ValueError("Changed image payload or missing matrix")
        expected = matrix.copy()
        expected[3:12:4] = sub(matrix[3:12:4], SHIFT)
        if moved != expected:
            raise ValueError(f"Incorrect local translation in {key}")
        parent = OFFSET if route["target"] in ("X", "Y") else ZERO
        before, after = saved_points(initial, []), saved_points(displaced, [])
        if (not before) != (key == "Images/X.osd"):
            raise ValueError("Wrong empty image")
        for p, q in zip(before, after, strict=True):
            if sub(add(p, parent), add(q, parent)) != SHIFT:
                raise ValueError("Unexpected change in Base")
            count += 3
    if count != 252:
        raise ValueError("Unexpected coordinate count")
    print("All eight OSD translations moved by", sub(ZERO, SHIFT), "then all eight files matched byte-for-byte")


def verify(server, installation, cam):
    first = load(EXAMPLE / "reference-points.json")[0]
    ref = first["referencePoints"]
    shifted = dict(ref, spindleFace=list(add(ref["spindleFace"], SHIFT)),
                   tableCenter=list(add(ref["tableCenter"], SHIFT)))
    if (shifted["spindleFace"] != [135, -60, 555] or shifted["tableCenter"] != [-25, 65, 105]
            or tuple(first["workpieceBase"]) != OFFSET):
        raise ValueError("Unexpected control points")
    assembly = load(EXAMPLE / "reference-nested.json")["assemblyPoses"]
    job = load(EXAMPLE / "nested-job.json")
    cases = [("original", ref, assembly), ("points", shifted, assembly),
             ("points and assembly", shifted, translate(assembly, SHIFT))]
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / "input"
        manifest, _, raw = prepare(source)
        bmp = bitmap()
        (manifest.parent / "Preview.bmp").write_bytes(bmp)
        original = snapshot(source)
        layout = dict(job["layout"], manifestSha256=sha256(manifest.read_bytes()).hexdigest())
        shared = dict(path=str(manifest), layout=layout, fixedNodeIds=job["fixedNodeIds"])
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        outputs, requests = [], []
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=100) as send:
            for _, points, world in cases:
                args = dict(shared, referencePoints=points, assemblyPoses=world)
                poses = call(send, "localize_assembly_poses", args)["poses"]
                if poses != localize(job["expected"], points, world):
                    raise ValueError("Unexpected localization")
                requests.append(dict(args, poses=poses, allowEmptyAxes=["X"],
                                     card=dict(image="Preview.bmp", sha256=sha256(bmp).hexdigest())))
            old = requests[0]["poses"]
            if requests[1]["poses"] != translate(old, sub(ZERO, SHIFT)) or requests[2]["poses"] != old:
                raise ValueError("Wrong displacement of local poses")
            for i, j in ((1, 0), (0, 1), (2, 1)):
                for tool in ("check_milling_export", "create_milling_draft"):
                    call(send, tool, dict(requests[i], poses=requests[j]["poses"]), "REFERENCE_CONFLICT")
            if list(root.rglob("MM_*.xml")):
                raise ValueError("Mixed poses left output")
            # With a consistent change of coordinates the original local matrices remain valid.
            requests[2]["poses"] = old
            for (name, points, world), request in zip(cases, requests, strict=True):
                sample = dict(first, comment=name, referencePoints=points)
                report = call(send, "check_milling_export", request)
                if not report["inputsAccepted"] or tuple(report["reference"]["axisY"]) != OFFSET:
                    raise ValueError("Unexpected preflight")
                draft = call(send, "create_milling_draft", request)
                verify_output(root, draft, sample, report["assignments"], raw, world, bmp)
                verify_inventory(draft, [r["image"] for r in job["expected"]], True)
                xml = Path(draft["xml"])
                digest, = [r["sha256"] for r in draft["inventory"]["files"] if r["path"] == xml.name]
                data = xml.read_bytes()
                if sha256(data).hexdigest() != digest or axis_y(ET.fromstring(data)) != OFFSET:
                    raise ValueError("Unexpected XML or AxisY")
                for control in (ref, shifted):
                    expected = compare_axis_y(control, OFFSET)
                    if not expected["matches"] or tuple(expected["delta"]) != ZERO:
                        raise ValueError("Expected identical relative coordinates")
                    result = call(send, TOOL, dict(path=str(xml), referencePoints=control))
                    check_report(result, expected, digest)
                outputs.append((xml, draft["inventory"]))
            compare_outputs(send, job["expected"], outputs)
        if set(root.rglob("MM_*.xml")) != {xml for xml, _ in outputs} or original != snapshot(source):
            raise ValueError("Unexpected outputs or changed input")
        print("Three drafts, six matching AxisY reports, five file comparisons, six pose conflicts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("server", "installation", "cam"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
