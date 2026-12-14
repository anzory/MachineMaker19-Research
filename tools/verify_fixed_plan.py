"""Research-only fixedNodeIds proposal over an existing MM-09 placement preview."""
import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from verify_base_points import HEAD, SLIDE, tetrahedron
from verify_fixed_images import check_draft
from verify_layout import EXAMPLE, compare, load, stdio_session


def fixed_id(axis, node_id):
    return axis + "Part" + sha256(node_id.encode("utf-8")).hexdigest()[:16].upper()


def plan_images(preview, fixed_node_ids, allow_empty_axes=(), empty_ids=()):
    """Input is a validated preview. Empty occurrence IDs come from geometry inspection."""
    if {n["id"]: n["parent"] for n in preview["nodes"]} != {"Base": None, "X": "Y", "Y": "Base", "Z": "Base"}:
        raise ValueError("TEMPLATE_TREE")
    rows = preview["assignments"]
    targets = {a["nodeId"]: a["target"] for a in rows}
    counts = Counter(targets.values())
    fixed = set()
    if not isinstance(fixed_node_ids, list):
        raise ValueError("FIXED_NODE")
    for node in fixed_node_ids:
        if not isinstance(node, str) or node not in targets or node in fixed:
            raise ValueError("FIXED_NODE")
        axis = targets[node]
        if axis == "Base" or counts[axis] < 2:
            raise ValueError("FIXED_TARGET")
        fixed.add(node)
    direct = [axis for node, axis in targets.items() if node not in fixed]
    if len(set(direct)) != len(direct):
        raise ValueError("TARGET_REUSED")
    if (len(set(allow_empty_axes)) != len(allow_empty_axes)
            or any(t not in direct or t == "Base" for t in allow_empty_axes)):
        raise ValueError("EMPTY_AXIS_TARGET")
    names, result = set(), []
    for row in rows:
        node, axis = row["nodeId"], row["target"]
        if node in empty_ids and (node in fixed or axis not in allow_empty_axes):
            raise ValueError("EMPTY_MESH")
        child = fixed_id(axis, node) if node in fixed else None
        name = child or axis
        if name in names:
            raise ValueError("FIXED_ID_COLLISION")
        names.add(name)
        result.append(dict(nodeId=node, target=axis, fixedId=child, image=f"Images/{name}.osd"))
    return result


def write_case(server, installation, cam_exe, report, rows, mesh, points, *, expect_digest_error=False):
    """Only generated samples with an independently checked plan enter the isolated writer."""
    if report["inputsAccepted"] or report["blockers"] != ["TARGET_REUSED"]:
        raise ValueError("Unexpected export guard")
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source_names = {"images/head.osd": "Head", "images/slide.osd": "Slide"}
        for path, data in mesh.items():
            (root / f"{source_names[path]}.osd").write_bytes(data)
        plan, matrices, sources, vertices = {}, {}, {}, {}
        children, direct = [], set()
        for row, assignment in zip(rows, report["assignments"], strict=True):
            if any(row[k] != assignment[k] for k in ("nodeId", "target")):
                raise ValueError("Mismatched occurrence")
            if assignment["status"] != "ok" and not (
                    assignment["status"] == "EMPTY_AXIS" and not row["fixedId"]):
                raise ValueError("Unexpected model status")
            key = row["fixedId"] or row["target"]
            if row["fixedId"]:
                children.append(key)
            else:
                direct.add(key)
            path = assignment["model"]
            matrices[key] = assignment["matrixRowMajor"]
            sources[key], vertices[key] = mesh[path], points[path]
            plan[key] = dict(matrix=matrices[key], sha256=assignment["sha256"], source=source_names[path])
        (root / "cases.json").write_text(json.dumps(plan), encoding="utf-8")
        probe = Path(__file__).with_name("Probe-FixedImages.ps1")
        proc = subprocess.run(["pwsh", "-NoProfile", "-File", str(probe), "-Server", str(server),
                               "-MachineMaker", str(installation), "-CamExe", str(cam_exe), "-CaseRoot", str(root),
                               "-OccurrencePlan"], capture_output=True, timeout=90)
        if expect_digest_error:
            if (not proc.returncode or b"OSD_DIGEST_MISMATCH" not in proc.stderr
                    or any(p.is_dir() for p in root.iterdir())):
                raise ValueError("Expected digest rejection before writing a draft")
            return
        if proc.returncode:
            raise ValueError(proc.stderr.decode("utf-8", "replace")[-800:])
        first, second = json.loads(proc.stdout.decode("utf-8-sig"))
        if first["id"] == second["id"] or first["guid"] == second["guid"]:
            raise ValueError("Draft reused an identifier")
        _, before, a = check_draft(root, first, children, direct, sources, matrices, vertices)
        _, after, b = check_draft(root, second, children, direct, sources, matrices, vertices)
        if before != after or any((root / f"{source_names[p]}.osd").read_bytes() != data for p, data in mesh.items()):
            raise ValueError("Image changed")
        return after, max(a, b)


def verify(server, installation, cam_exe):
    fixture = load(EXAMPLE / "fixed-example.json")
    doc = load(EXAMPLE / "example.mm.json")
    doc["diagnostics"] = []
    points = {"images/head.osd": HEAD, "images/slide.osd": SLIDE}
    mesh = {path: tetrahedron(vertices) for path, vertices in points.items()}
    max_error = 0
    previews = drafts = 0
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=240) as send:
        root = Path(temp)
        manifest = root / "case.mm.json"
        (root / "images").mkdir()
        for entry in doc["models"]:
            data = mesh[entry["path"]]
            entry["sha256"] = sha256(data).hexdigest()
            (root / entry["path"]).write_bytes(data)

        def call(name, request):
            reply = send("tools/call", dict(name=name, arguments=request))
            text = reply["content"][0]["text"]
            if reply.get("isError"):
                raise ValueError(text[:160])
            return json.loads(text)

        for axis in ("X", "Y", "Z"):
            layout = deepcopy(fixture["layout"])
            for binding in layout["bindings"]:
                binding["target"] = axis if binding["target"] == "X" else ("X" if axis == "Z" else "Z")
            for ids in (fixture["fixedNodeIds"], fixture["fixedNodeIds"][:1]):
                baseline = None
                for label in ("Carriage", "Суппорт № 1"):
                    for node in doc["nodes"]:
                        if node["model"] == "images/slide.osd":
                            node["name"] = label
                    manifest.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
                    orders = list(permutations(layout["bindings"]))
                    if label != "Carriage":
                        orders.reverse()
                    for i, order in enumerate(orders):
                        args = dict(path=str(manifest), layout=dict(layout, bindings=list(order)),
                                    poses=load(EXAMPLE / "poses.json"))
                        preview = call("preview_machine_placements", args)
                        rows = plan_images(preview, ids if i % 2 == 0 else ids[::-1])
                        if axis == "X" and len(ids) == 2:
                            compare(fixture["expected"], rows)
                        if baseline is None:
                            baseline = rows
                        compare(baseline, rows)
                        previews += 1
                    legacy = call("check_milling_export", args)
                    if legacy["inputsAccepted"] or legacy["blockers"] != ["TARGET_REUSED"]:
                        raise ValueError("Expected the existing export guard")
                    images, error = write_case(server, installation, cam_exe, legacy, rows, mesh, points)
                    if (manifest.read_text(encoding="utf-8") != json.dumps(doc, ensure_ascii=False)
                            or any((root / p).read_bytes() != data for p, data in mesh.items())):
                        raise ValueError("Placement source changed")
                    if label == "Carriage":
                        original = images
                    elif original != images:
                        raise ValueError("CAD label affected output")
                    max_error = max(error, max_error)
                    drafts += 2
    print(f"Fixed proposal: {previews} previews, {drafts} drafts, maximum error {max_error:.3g}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in (args.server, args.installation, args.cam_exe)))
