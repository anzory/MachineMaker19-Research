"""Verify a generated STEP pair through native export, MCP stdio and static draft readback."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import BASE, TOLERANCE, saved_points
from verify_fixed_images import check_xml
from verify_fixed_plan import plan_images
from verify_layout import EXAMPLE, load, stdio_session
from verify_milling_worker import check_image, split_pose
from verify_step_pair import export


def check_points(source, saved, chain, matrix, corner):
    if not check_image(saved, split_pose(source)[0], matrix):
        raise ValueError("Missing output Matrix")
    # Vertices of this checked fixture are already in the assembly frame.
    expected = [(x-5, 6-z, 9+y) for x, y, z in saved_points(source, [])]
    actual = saved_points(saved, chain)
    delta = [abs(a-b) for p, q in zip(expected, actual, strict=True) for a, b in zip(p, q, strict=True)]
    if not all(d <= TOLERANCE for d in delta) or corner not in expected:
        raise ValueError("Unexpected Base coordinates")
    return actual, max(delta)


def run_case(send, root, manifest, confirmed, nodes, raw, targets):
    assignments = [dict(nodeId=n["id"], target=t, model=n["model"])
                   for n, t in zip(nodes, targets, strict=True)]
    bindings = [dict(nodeId=a["nodeId"], target=a["target"]) for a in reversed(assignments)]
    layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"], bindings=bindings)
    fixed = [n["id"] for n in reversed(nodes)] if targets == "ZZ" else []
    options = dict(fixedNodeIds=fixed) if fixed else {}
    base = dict(frame="Base", units="mm",
                placements=[dict(nodeId=n["id"], matrixRowMajor=list(BASE)) for n in reversed(nodes)])

    def call(name, path=confirmed, error=None, **extra):
        args = dict(path=str(path), layout=layout, **extra)
        result = send("tools/call", dict(name=name, arguments=args))
        text = result["content"][0]["text"]
        if error and result.get("isError") and text.rsplit(": ", 1)[-1] == error:
            return
        if error or result.get("isError"):
            raise ValueError(f"{name}: {text[:180]}")
        return json.loads(text)

    preview = call("preview_machine_layout", manifest)
    if preview["assignments"] != assignments or preview["diagnostics"]:
        raise ValueError("Unexpected assignments")
    routes = plan_images(preview, fixed)
    call("localize_milling_poses", manifest, error="POSE_UNITS", basePoses=base, **options)
    poses = call("localize_milling_poses", basePoses=base, **options)["poses"]
    local = []
    for row in assignments:
        matrix = list(BASE)
        matrix[11] = -391 if row["target"] == "Z" else 9
        local.append(dict(nodeId=row["nodeId"], matrixRowMajor=matrix))
    if poses != dict(units="mm", placements=local):
        raise ValueError("Unexpected local pose")
    call("check_milling_export", manifest, error="POSE_UNITS", poses=poses, **options)
    call("create_milling_draft", manifest, error="MILLING_INPUT_REJECTED", poses=poses, **options)
    plan = call("check_milling_export", poses=poses, **options)
    if plan["blockers"] or not plan["inputsAccepted"]:
        raise ValueError(plan["blockers"])
    for row, a, p, route in zip(plan["assignments"], assignments, local, routes, strict=True):
        expected = dict(a, **p, status="ok", sha256=sha256(raw[a["model"]]).hexdigest(), ch="not_requested")
        expected["image"] = route["image"]
        if fixed:
            expected["fixedId"] = route["fixedId"]
        if row != expected:
            raise ValueError(f"Incorrect plan {row}")
    draft = call("create_milling_draft", poses=poses, **options)
    xml, chains = check_draft_tree(root, draft, routes)
    count, delta = 0, 0
    corners = ((6, -27, 31), (-19, -38, 18))
    for a, r, p, corner in zip(assignments, routes, local, corners, strict=True):
        saved = (xml.parent / r["image"]).read_bytes()
        points, error = check_points(raw[a["model"]], saved, chains[a["target"]], p["matrixRowMajor"], corner)
        count += 3 * len(points)
        delta = max(delta, error)
    print(f"{targets}: {count} coordinates, max error {delta:.3g} mm, images {[r['image'] for r in routes]}")
    return xml


def check_draft_tree(root, draft, routes):
    xml = Path(draft["xml"]).resolve(strict=True)
    if (xml.parent.parent.parent != root or xml.stem != draft["id"] or not draft["readBack"]
            or draft["imageCount"] != len(routes) or any(draft[k] for k in ("camVerified", "motionChecked", "chChecked"))):
        raise ValueError("Unexpected draft")
    machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    if machine.get("ID") != xml.stem or machine.find("GUID").get("DefaultValue") != draft["guid"]:
        raise ValueError("Draft identity")
    children = [r["fixedId"] for r in routes if r["fixedId"]]
    direct = {r["target"] for r in routes if not r["fixedId"]}
    chains = check_xml(machine, children, direct)
    if chains != {"Base": [], "X": [], "Y": [], "Z": [400]}:
        raise ValueError("Unexpected static transformations")
    if set((xml.parent / "Images").iterdir()) != {xml.parent / r["image"] for r in routes}:
        raise ValueError("Image set")
    return xml, chains


def verify(server, installation, cam_exe):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / "STEP"
        source.mkdir()
        count, rows, manifest, _ = export(installation, source)
        doc = load(manifest)
        nodes = [n for n in doc["nodes"] if n["model"] is not None]
        raw = {n["model"]: (manifest.parent / n["model"]).read_bytes() for n in nodes}
        print(f"{count} CAD nodes, occurrences {[r[0] for r in rows]}")
        # Only this generated millimetre fixture passed the independent vertex checks in export().
        confirmed = manifest.with_name("pair-confirmed.mm.json")
        with confirmed.open("x", encoding="utf-8") as file:
            json.dump(dict(doc, units="mm"), file)
        originals = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam_exe), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=120) as send:
            outputs = [run_case(send, root, manifest, confirmed, nodes, raw, t) for t in ("XZ", "ZZ")]
        if len(set(outputs)) != 2 or set(root.glob("*/*/MM_*.xml")) != set(outputs):
            raise ValueError("Unexpected number of drafts")
        if originals != {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}:
            raise ValueError("STEP export changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)))
