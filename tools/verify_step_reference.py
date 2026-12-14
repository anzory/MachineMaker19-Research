"""Independently verify Twin STEP placement in Base for two reviewed orders and spindle references."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import TOLERANCE, saved_points
from verify_fixed_plan import plan_images
from verify_layout import EXAMPLE, load, stdio_session
from verify_milling_files import verify_inventory
from verify_milling_files_mcp import check
from verify_milling_worker import IDENTITY, check_image, split_pose
from verify_reference_layout import transform
from verify_reference_points import ZERO, add, pose as offset_matrix, sub, translation
from verify_reference_recheck import axis_y, compare_axis_y
from verify_reference_recheck_mcp import TOOL, check_report
from verify_step_fixed_pin import call, compare_orders, snapshot
from verify_step_nested import TARGETS, controls
from verify_step_pair import primitives
from verify_step_reorder import read_case


def check_corner(data, saved, label, parent, nodes):
    """Second spindle reference, including @anzory's CA/DA controls from Research #1, 7699856917."""
    examples = {
        "CA": ((111, -28, 58), (146, -118, -7), (-14, 32, -422)),
        "CB": ((86, -41, 69), (121, -131, 4), (-39, 19, -411)),
        "DA": ((-69, 87, 37), (-194, 147, -443), (-194, 147, -443)),
        "DB": ((-94, 76, 24), (-219, 136, -456), (-219, 136, -456)),
    }
    point, local, world = examples[label]
    surface, lines, _ = primitives(data)
    if (controls(label)[0] != point or surface.count(point) != 3
            or lines.count(point) != {10: 0, 14: 3}[nodes]):
        raise ValueError(f"Unexpected control vertex count in {label}")
    m = split_pose(saved)[1]
    p = offset_matrix(parent)
    product = [sum(p[4*i+k] * m[4*k+j] for k in range(4)) for i in range(4) for j in range(4)]
    if (product != offset_matrix((-125, 60, -480)) or transform(m, point) != local
            or transform(product, point) != world):
        raise ValueError(f"Unexpected control transform in {label}")


def review(send, case, ref):
    # read_case identified each of the four synthetic millimetre parts by its exported vertices.
    doc = load(case.manifest)
    if doc["units"] != "unknown" or doc["nodes"] != case.nodes:
        raise ValueError("Unexpected export")
    bindings, world = [], []
    for row in case.rows:
        key, target = row["nodeId"], row["target"]
        if TARGETS[case.labels[key]] != target:
            raise ValueError("Target mismatch")
        bindings.append(dict(nodeId=key, target=target))
        world.append(dict(nodeId=key, matrixRowMajor=IDENTITY.copy()))
    layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"],
                  bindings=bindings[::-1], manifestSha256=case.digest)
    assembly = dict(frame="assembly-zero", units="mm", placements=world[::-1])
    fixed = [b["nodeId"] for b in reversed(bindings)]
    args = dict(path=str(case.manifest), layout=layout, fixedNodeIds=fixed,
                referencePoints=ref, assemblyPoses=assembly)
    call(send, "localize_assembly_poses", args, "POSE_UNITS")
    confirmed = case.manifest.with_name("reviewed.mm.json")
    with confirmed.open("xb") as file:
        file.write(json.dumps(dict(doc, units="mm"), ensure_ascii=False).encode("utf-8"))
    layout = dict(layout, manifestSha256=sha256(confirmed.read_bytes()).hexdigest())
    preview = call(send, "preview_machine_layout", dict(path=str(confirmed), layout=layout))
    if preview["assignments"] != case.rows or preview["diagnostics"]:
        raise ValueError("Unexpected preview")
    return dict(args, path=str(confirmed), layout=layout), plan_images(preview, fixed)


def plan(send, args, routes, sample, case):
    ref = sample["referencePoints"]
    request = dict(args, referencePoints=ref)
    poses = call(send, "localize_assembly_poses", request)["poses"]
    expected = []
    for route in routes:
        matrix = IDENTITY.copy()
        matrix[3:12:4] = sub(ZERO, ref["tableCenter" if route["target"] == "X" else "spindleFace"])
        expected.append(dict(nodeId=route["nodeId"], matrixRowMajor=matrix))
    if poses != dict(units="mm", placements=expected):
        raise ValueError("Expected translations only, without reapplying STEP transforms")
    job = dict(request, poses=poses)
    report = call(send, "check_milling_export", job)
    if not report["inputsAccepted"] or report["blockers"] or report["reference"]["axisY"] != sample["workpieceBase"]:
        raise ValueError("Incorrect preflight")
    for row, pose, route, actual in zip(case.rows, expected, routes, report["assignments"], strict=True):
        wanted = row | pose | route | dict(status="ok", sha256=case.hashes[row["nodeId"]], ch="not_requested")
        if not route["fixedId"] or actual != wanted:
            raise ValueError("Unexpected assignment")
    return job


def inspect(send, root, draft, case, job, routes, sample):
    xml = Path(draft["xml"]).resolve(strict=True)
    if (xml.parent.parent.parent != root or xml.stem != draft["id"] or draft["imageCount"] != 4
            or not draft["temporary"] or not draft["readBack"]
            or any(draft[k] for k in ("editorVerified", "camVerified", "motionChecked", "chChecked"))):
        raise ValueError("Unexpected output")
    verify_inventory(draft, [r["image"] for r in routes], False)
    check(send, xml.parent, draft["inventory"], dict(matches=True, missing=[], changed=[], extra=[]))
    digest, = [r["sha256"] for r in draft["inventory"]["files"] if r["path"] == xml.name]
    data = xml.read_bytes()
    tree = ET.fromstring(data)
    delta = axis_y(tree)
    ref = sample["referencePoints"]
    if sha256(data).hexdigest() != digest or list(delta) != sample["workpieceBase"]:
        raise ValueError("Incorrect AxisY or XML digest")
    report = call(send, TOOL, dict(path=str(xml), referencePoints=ref))
    check_report(report, compare_axis_y(ref, delta), digest)
    machine, = tree.findall("SCType[@Type='AbstractMachine']")
    if machine.get("ID") != draft["id"] or machine.find("GUID").get("DefaultValue") != draft["guid"]:
        raise ValueError("Wrong machine identity")
    schema = machine.find("Schema")
    if len(schema.findall(".//ImageFile")) != 4:
        raise ValueError("Unexpected image count")
    result, errors = {}, []
    for row, route, pose in zip(case.rows, routes, job["poses"]["placements"], strict=True):
        key = row["nodeId"]
        target = row["target"]
        axis, = schema.findall(f".//SCType[@ID='Axis{target}']")
        child, = axis.findall(f"SCType[@ID='{route['fixedId']}']")
        if (translation(child) != ZERO or child.find("ParameterName") is not None
                or child.find("ImageFile").get("DefaultValue").replace(chr(92), "/") != route["image"]):
            raise ValueError("Wrong Fixed attachment")
        raw = (case.manifest.parent / row["model"]).read_bytes()
        saved = (xml.parent / route["image"]).read_bytes()
        if sha256(raw).hexdigest() != case.hashes[key] or not check_image(saved, split_pose(raw)[0], pose["matrixRowMajor"]):
            raise ValueError("Changed source or missing Matrix")
        label = case.labels[key]
        parent = delta if target == "X" else ZERO
        if sample["comment"] == "7696838427":
            check_corner(raw, saved, label, parent, len(case.nodes))
        actual = [add(p, parent) for p in saved_points(saved, [])]
        expected = [sub(p, ref["spindleFace"]) for p in saved_points(raw, [])]
        if not set(sub(p, ref["spindleFace"]) for p in controls(label)).issubset(expected):
            raise ValueError("Missing control corners")
        for a, b in zip(actual, expected, strict=True):
            errors.extend(abs(v) for v in sub(a, b))
        result[label] = (route["fixedId"], actual)
    # Counts for the two reviewed native exporters of this generated STEP only.
    if len(errors) != {10: 144, 14: 624}.get(len(case.nodes)) or not all(v <= TOLERANCE for v in errors):
        raise ValueError("Vertex mismatch in Base")
    print(sample["comment"], len(errors), "coordinates, max error", max(errors), "mm")
    return xml, result


def verify(server, installation, cam):
    samples = load(EXAMPLE / "reference-points.json")
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / "input"
        source.mkdir()
        cases = [read_case(installation, source / key, key == "DC") for key in ("CD", "DC")]
        if cases[0].nodes != cases[1].nodes or cases[0].digest == cases[1].digest:
            raise ValueError("Expected identical paths and different manifests")
        original = snapshot(source)
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        outputs = set()
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=120) as send:
            plans = [review(send, case, samples[0]["referencePoints"]) for case in cases]
            checked = snapshot(source)
            for i, sample in enumerate(samples):
                jobs = [plan(send, args, routes, sample, case)
                        for case, (args, routes) in zip(cases, plans, strict=True)]
                if i == 0:
                    for current, other in (jobs, jobs[::-1]):
                        stale = dict(current, path=other["path"])
                        call(send, "localize_assembly_poses", {k: v for k, v in stale.items() if k != "poses"},
                             "LAYOUT_MANIFEST_MISMATCH")
                        for tool in ("check_milling_export", "create_milling_draft"):
                            call(send, tool, stale, "LAYOUT_MANIFEST_MISMATCH")
                    if list(root.rglob("MM_*.xml")):
                        raise ValueError("Stale plan produced output")
                results = []
                for case, job, (_, routes) in zip(cases, jobs, plans, strict=True):
                    draft = call(send, "create_milling_draft", job)
                    xml, points = inspect(send, root, draft, case, job, routes, sample)
                    outputs.add(xml)
                    results.append(points)
                print("CD vs DC maximum", compare_orders(*results), "mm")
        if len(outputs) != 4 or set(root.rglob("MM_*.xml")) != outputs:
            raise ValueError("Unexpected output count")
        if snapshot(source) != checked or any(checked.get(p) != h for p, h in original.items()):
            raise ValueError("Input changed")
        print("Four drafts verified, two unit and six stale requests rejected")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("server", "installation", "cam"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
