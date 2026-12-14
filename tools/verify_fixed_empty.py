"""Check a metadata-only X and two distinct fixed images without starting CAM."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from verify_base_points import HEAD, SLIDE, tetrahedron
from verify_fixed_plan import plan_images, write_case
from verify_layout import EXAMPLE, load, stdio_session
from verify_line_blocks import HEADER
from verify_milling_worker import IDENTITY


SHARED = "images/slide.osd"
DIRECT = "images/head.osd"
MATRIX = struct.pack("<B16d", 7, *IDENTITY)
EMPTY = HEADER + bytes([5, 0]) + MATRIX


def verify(server, installation, cam_exe):
    surface, replacement = tetrahedron(SLIDE), tetrahedron(HEAD)
    fixture = load(EXAMPLE / "fixed-example.json")
    ids = fixture["fixedNodeIds"]
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=120) as send:
        root = Path(temp).resolve()
        manifest = root / "case.mm.json"
        (root / "images").mkdir()

        def call(name, args):
            reply = send("tools/call", dict(name=name, arguments=args))
            text = reply["content"][0]["text"]
            if reply.get("isError"):
                raise ValueError(text[:160])
            return json.loads(text)

        def check(shared, direct, allow, statuses, error=None, *, stale=False):
            doc = load(EXAMPLE / "example.mm.json")
            doc["diagnostics"] = []
            layout = load(EXAMPLE / "fixed-example.json")["layout"]
            poses = load(EXAMPLE / "poses.json")
            for binding in layout["bindings"]:
                binding["target"] = "X"
            mesh = {SHARED: shared}
            if direct is None:
                doc["nodes"][-1]["model"] = None
                doc["models"] = [m for m in doc["models"] if m["path"] == SHARED]
                layout["bindings"] = [b for b in layout["bindings"] if b["nodeId"] in ids]
                poses["placements"] = [p for p in poses["placements"] if p["nodeId"] in ids]
                (root / DIRECT).unlink(missing_ok=True)
            else:
                mesh[DIRECT] = direct
            for entry in doc["models"]:
                path = entry["path"]
                data = mesh[path]
                (root / path).write_bytes(data)
                expected = surface if stale and path == SHARED else data
                entry["sha256"] = sha256(expected).hexdigest()
            original = json.dumps(doc).encode()
            manifest.write_bytes(original)
            job = dict(path=str(manifest), layout=layout, poses=poses)
            preview = call("preview_machine_placements", job)
            report = call("check_milling_export", dict(job, allowEmptyAxes=allow) if allow else job)
            blockers = ["TARGET_REUSED"]
            if error == "MODEL_UNAVAILABLE" or (error == "EMPTY_MESH" and not allow):
                blockers.append(error)
            assignments = report["assignments"]
            if (report["inputsAccepted"] or report["blockers"] != blockers
                    or [a["status"] for a in assignments] != statuses):
                raise ValueError((report["blockers"], [a["status"] for a in assignments]))
            hashes = {m["path"]: m["sha256"] for m in doc["models"]}
            for a, b in zip(assignments, preview["assignments"], strict=True):
                if (any(a[k] != b[k] for k in ("nodeId", "target", "model", "matrixRowMajor"))
                        or a["sha256"] != hashes[a["model"]]):
                    raise ValueError("Placement or digest disagreement")
            if manifest.read_bytes() != original or any((root / p).read_bytes() != v for p, v in mesh.items()):
                raise ValueError("MCP changed an input")
            if error == "MODEL_UNAVAILABLE":
                return
            empty = [a["nodeId"] for a in assignments if a["status"] in ("EMPTY_AXIS", "OSD_NO_PRIMITIVES")]
            try:
                rows = plan_images(preview, ids, allow, empty)
            except ValueError as exc:
                if str(exc) != error:
                    raise
                return
            if error or rows[:2] != fixture["expected"][:2]:
                raise ValueError("Unexpected fixed plan")
            if direct is not None and rows[2:] != [
                    dict(nodeId="/Items/2", target="X", fixedId=None, image="Images/X.osd")]:
                raise ValueError("Unexpected direct plan")
            return report, rows, mesh

        ok, blank = "ok", "EMPTY_AXIS"
        check(surface, EMPTY, [], [ok, ok, "OSD_NO_PRIMITIVES"], "EMPTY_MESH")
        check(EMPTY, surface, ["X"], [blank, blank, ok], "EMPTY_MESH")
        check(surface, None, ["X"], [ok, ok], "EMPTY_AXIS_TARGET")
        check(surface, EMPTY + MATRIX, ["X"], [ok, ok, "OSD_MULTIPLE_MATRICES"], "MODEL_UNAVAILABLE")
        check(replacement, EMPTY, ["X"], ["OSD_DIGEST_MISMATCH"] * 2 + [blank], "MODEL_UNAVAILABLE", stale=True)
        args = server, installation, cam_exe
        points = {SHARED: SLIDE, DIRECT: None}
        report, rows, mesh = check(surface, EMPTY, ["X"], [ok, ok, blank])
        for path in (SHARED, DIRECT):
            changed = dict(mesh)
            changed[path] = replacement
            write_case(*args, report, rows, changed, points, expect_digest_error=True)
        full, a = write_case(*args, report, rows, mesh, points)
        report, rows, mesh = check(surface, None, [], [ok, ok])
        sparse, b = write_case(*args, report, rows, mesh, points)
        if ({k: v for k, v in full.items() if k != "X"} != sparse or len(set(sparse.values())) != 2
                or len(full) != 3 or len(sparse) != 2):
            raise ValueError("Child images changed or collapsed")
        print(f"Fixed X: 7 preflights, 2 rejected writes, 4 drafts, maximum error {max(a, b):.3g}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)))
