"""Cross-check Base poses on two fixed children of Z using only synthetic inputs."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_base_points import HEAD, SLIDE, compare_points, saved_points, tetrahedron
from verify_fixed_plan import plan_images, write_case
from verify_layout import EXAMPLE, load, stdio_session


FIRST_IN_BASE = {
    "/Items/0/Items/0": (28.125, -11.25, 6.75),
    "/Items/1": (19.125, -6.25, -0.25),
    "/Items/2": (17.125, -7.25, 406.75),
}


def verify(server, installation, cam_exe):
    fixture = load(EXAMPLE / "fixed-example.json")
    doc = load(EXAMPLE / "example.mm.json")
    doc["diagnostics"] = []
    order = [n["id"] for n in doc["nodes"] if n["model"] is not None]
    ids = fixture["fixedNodeIds"]
    base = load(EXAMPLE / "base-poses.json")
    original = {p["nodeId"]: p["matrixRowMajor"] for p in base["placements"]}
    points = {"images/head.osd": HEAD, "images/slide.osd": SLIDE}
    data = {path: tetrahedron(vertices) for path, vertices in points.items()}
    for model in doc["models"]:
        model["sha256"] = sha256(data[model["path"]]).hexdigest()
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=120) as send:
        root = Path(temp).resolve()
        (root / "images").mkdir()
        for path, raw in data.items():
            (root / path).write_bytes(raw)

        def call(name, request, error=None):
            reply = send("tools/call", dict(name=name, arguments=request))
            text = reply["content"][0]["text"]
            if error:
                if not reply.get("isError") or text.rsplit(": ", 1)[-1] != error:
                    raise ValueError(f"Expected {error}, got {text[:160]}")
                return
            if reply.get("isError"):
                raise ValueError(text[:160])
            return json.loads(text)

        def select(nodes):
            tree = [n if n["id"] in nodes else dict(n, model=None) for n in doc["nodes"]]
            models = [m for m in doc["models"] if any(n["model"] == m["path"] for n in tree)]
            manifest = root / "case.mm.json"
            manifest.write_bytes(json.dumps(dict(doc, nodes=tree, models=models)).encode())
            bindings = [dict(nodeId=n, target="Z") for n in reversed(nodes)]
            request = dict(path=str(manifest), layout=dict(fixture["layout"], bindings=bindings))
            poses = dict(base, placements=[p for p in base["placements"] if p["nodeId"] in nodes])
            return request, poses, {m["path"]: data[m["path"]] for m in models}

        local = []
        for node, z in zip(order, [-396.25, -397.25, 1.75], strict=True):
            request, poses, _ = select([node])
            result = call("localize_milling_poses", dict(request, basePoses=poses))
            row, = result["poses"]["placements"]
            expected = original[node].copy()
            expected[11] = z
            if row != dict(nodeId=node, matrixRowMajor=expected) or result["poses"]["units"] != "mm":
                raise ValueError("Unexpected single Z conversion")
            local.append(row)

        max_error = 0
        for direct in (True, False):
            nodes = order if direct else order[:2]
            request, poses, mesh = select(nodes)
            raw = Path(request["path"]).read_bytes()
            call("localize_milling_poses", dict(request, basePoses=poses), "TARGET_REUSED")
            job = dict(request, poses=dict(units="mm", placements=list(reversed(local[:len(nodes)]))))
            preview = call("preview_machine_placements", job)
            report = call("check_milling_export", job)
            rows = plan_images(preview, ids)
            names = ["ZPartC713CF9B4B007470", "ZPart129E9A0A9CFE657C"] + (["Z"] if direct else [])
            for node, name, pose, row, a, b in zip(nodes, names, local[:len(nodes)], rows,
                                                    preview["assignments"], report["assignments"], strict=True):
                if (row["nodeId"] != node or row["image"] != f"Images/{name}.osd"
                        or any(r["nodeId"] != node or r["matrixRowMajor"] != pose["matrixRowMajor"]
                               or r["target"] != "Z" for r in (a, b))
                        or a["model"] != b["model"] or b["status"] != "ok"):
                    raise ValueError("Unexpected Z routing")
            images, error = write_case(server, installation, cam_exe, report, rows, mesh, points)
            max_error = max(max_error, error)
            for name, node, assignment in zip(names, nodes, report["assignments"], strict=True):
                # Compare against the original Base pose, independently of the derived local pose.
                saved = images[name]
                expected_points = points[assignment["model"]]
                delta, first = compare_points(saved, [400], "Base", expected_points, original[node])
                max_error = max(max_error, delta)
                if any(abs(x-y) > 1e-8 for x, y in zip(first, FIRST_IN_BASE[node], strict=True)):
                    raise ValueError("Unexpected first point in Base")
                for chain, shift in (([], -400), ([400, 400], 400)):
                    if abs(saved_points(saved, chain)[0][2] - FIRST_IN_BASE[node][2] - shift) > 1e-8:
                        raise ValueError("Unexpected sensitivity to missing or doubled Z offset")
            if direct:
                full = images
            elif images != {k: v for k, v in full.items() if k != "Z"} or len(set(images.values())) != 2:
                raise ValueError("Child images changed or collapsed")
            if (Path(request["path"]).read_bytes() != raw
                    or any((root / p).read_bytes() != v for p, v in data.items())):
                raise ValueError("Input changed")
        print(f"Fixed Z: 3 single conversions, 4 repeated-target guards, 4 drafts, maximum error {max_error:.3g}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)))
