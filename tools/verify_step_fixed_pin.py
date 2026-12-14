"""Verify reviewed and stale assignments on two orders of the generated Twin STEP."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from verify_base_points import BASE, TOLERANCE
from verify_fixed_plan import plan_images
from verify_layout import EXAMPLE, load, stdio_session
from verify_step_draft import check_draft_tree, check_points
from verify_step_nested import TARGETS, controls
from verify_step_reorder import read_case


CORNERS = {"CA": (106, -52, -19), "CB": (81, -63, -32), "DA": (-74, -31, 96), "DB": (-99, -18, 85)}


def snapshot(folder):
    return {p: sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file()}


def call(send, tool, args, expected=None):
    reply = send("tools/call", dict(name=tool, arguments=args))
    text = reply["content"][0]["text"]
    if expected and reply.get("isError") and text.rsplit(": ", 1)[-1] == expected:
        return
    if expected or reply.get("isError"):
        raise ValueError(f"{tool} expected {expected}, got {text[:160]}")
    return json.loads(text)


def review(send, case):
    # read_case has checked the four placements of our own millimetre fixture.
    doc = load(case.manifest)
    if doc["units"] != "unknown" or doc["nodes"] != case.nodes:
        raise ValueError("Unexpected native manifest")
    bindings, world, local = [], [], []
    for row in case.rows:
        key, target = row["nodeId"], row["target"]
        label = case.labels[key]
        x, y, z = controls(label)[0]
        if (x-5, 6-z, y+9) != CORNERS[label] or target != TARGETS[label]:
            raise ValueError("Control point or target")
        bindings.append(dict(nodeId=key, target=target))
        world.append(dict(nodeId=key, matrixRowMajor=list(BASE)))
        matrix = list(BASE)
        matrix[11] = 9 if target == "X" else -391
        local.append(dict(nodeId=key, matrixRowMajor=matrix))
    layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"],
                  bindings=bindings[::-1], manifestSha256=case.digest)
    base = dict(frame="Base", units="mm", placements=world[::-1])
    fixed = [b["nodeId"] for b in reversed(bindings)]
    call(send, "localize_milling_poses", dict(path=str(case.manifest), layout=layout, basePoses=base,
                                             fixedNodeIds=fixed), "POSE_UNITS")
    confirmed = case.manifest.with_name("reviewed.mm.json")
    with confirmed.open("xb") as file:
        file.write(json.dumps(dict(doc, units="mm"), ensure_ascii=False).encode("utf-8"))
    layout = dict(layout, manifestSha256=sha256(confirmed.read_bytes()).hexdigest())
    preview_args = dict(path=str(confirmed), layout=layout)
    preview = call(send, "preview_machine_layout", preview_args)
    if preview["assignments"] != case.rows or preview["diagnostics"]:
        raise ValueError("Unexpected assignments")
    routes = plan_images(preview, fixed)
    args = dict(preview_args, fixedNodeIds=fixed)
    poses = call(send, "localize_milling_poses", dict(args, basePoses=base))["poses"]
    if poses != dict(units="mm", placements=local):
        raise ValueError("Local pose mismatch")
    job = dict(args, poses=poses)
    plan = call(send, "check_milling_export", job)
    if not plan["inputsAccepted"] or plan["blockers"]:
        raise ValueError(plan["blockers"])
    for row, pose, route, actual in zip(case.rows, local, routes, plan["assignments"], strict=True):
        expected = row | pose | route | dict(status="ok", sha256=case.hashes[row["nodeId"]], ch="not_requested")
        if not route["fixedId"] or actual != expected:
            raise ValueError("Incorrect Fixed plan")
    return job, routes


def read_output(root, draft, case, job, routes):
    xml, chains = check_draft_tree(root, draft, routes)
    result = {}
    count, delta = 0, 0
    for row, pose, route in zip(case.rows, job["poses"]["placements"], routes, strict=True):
        key = row["nodeId"]
        label = case.labels[key]
        source = (case.manifest.parent / row["model"]).read_bytes()
        if sha256(source).hexdigest() != case.hashes[key]:
            raise ValueError("Input changed")
        saved = (xml.parent / route["image"]).read_bytes()
        points, error = check_points(source, saved, chains[row["target"]], pose["matrixRowMajor"], CORNERS[label])
        count += 3 * len(points)
        delta = max(delta, error)
        result[label] = (route["fixedId"], points)
    print(f"{count} coordinates, max error {delta:.3g} mm, IDs {[(k, v[0]) for k, v in result.items()]}")
    return xml, result


def compare_orders(first, second):
    if set(first) != set(TARGETS) or set(second) != set(TARGETS):
        raise ValueError("Missing placement")
    maximum = 0
    for label, (old, before) in first.items():
        new, after = second[label]
        if old == new or not all(i.startswith(TARGETS[label] + "Part") for i in (old, new)):
            raise ValueError("Unexpected child identity")
        for p, q in zip(before, after, strict=True):
            for x, y in zip(p, q, strict=True):
                if not abs(x-y) <= TOLERANCE:
                    raise ValueError("Reordered placement changed in Base")
                maximum = max(maximum, abs(x-y))
    return maximum


def verify(server, installation, cam_exe):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / "input"
        source.mkdir()
        cases = [read_case(installation, source / key, key == "DC") for key in ("CD", "DC")]
        if cases[0].nodes != cases[1].nodes or cases[0].digest == cases[1].digest:
            raise ValueError("Expected identical paths and different manifests")
        original = snapshot(source)
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam_exe), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=120) as send:
            plans = [review(send, case) for case in cases]
            checked = snapshot(source)
            for (job, _), (other, _) in (plans, plans[::-1]):
                stale = dict(job, path=other["path"])
                for tool in ("check_milling_export", "create_milling_draft"):
                    call(send, tool, stale, "LAYOUT_MANIFEST_MISMATCH")
            if list(root.rglob("MM_*.xml")):
                raise ValueError("Draft created with a stale plan")
            outputs = [read_output(root, call(send, "create_milling_draft", job), case, job, routes)
                       for case, (job, routes) in zip(cases, plans, strict=True)]
        if len({xml for xml, _ in outputs}) != 2 or set(root.rglob("MM_*.xml")) != {xml for xml, _ in outputs}:
            raise ValueError("Unexpected draft set")
        error = compare_orders(outputs[0][1], outputs[1][1])
        if snapshot(source) != checked or any(checked.get(p) != h for p, h in original.items()):
            raise ValueError("Source changed during verification")
        print(f"Four stale requests rejected, two reviewed drafts, CD vs DC max error {error:.3g} mm")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)))
