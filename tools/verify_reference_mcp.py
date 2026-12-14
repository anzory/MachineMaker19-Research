"""Cross-check assembly-zero localization and preflight via stdio without writing a machine."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from verify_layout import EXAMPLE, load, stdio_session
from verify_nested_layout import prepare
from verify_reference_layout import transform, verify_case
from verify_reference_points import sub

LOCAL = "localize_assembly_poses"
CHECK = "check_milling_export"


def verify(server, installation):
    job = load(EXAMPLE / "nested-job.json")
    example = load(EXAMPLE / "reference-nested.json")
    assembly = example["assemblyPoses"]
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=100) as send:
        manifest, _, _ = prepare(Path(temp) / "nested")
        original = manifest.read_bytes()
        card = (EXAMPLE / "card-selective20/Preview.bmp").read_bytes()
        (manifest.parent / "Preview.bmp").write_bytes(card)
        digest = sha256(card).hexdigest()
        layout = dict(job["layout"], manifestSha256=sha256(original).hexdigest())
        shared = dict(path=str(manifest), layout=layout)
        schema = {t["name"]: t["inputSchema"] for t in send("tools/list", {})["tools"]}
        for name in (LOCAL, CHECK):
            required = {"path", "layout"} | ({"referencePoints", "assemblyPoses"} if name == LOCAL else {"poses"})
            props = schema[name]["properties"]
            if (set(schema[name]["required"]) != required or "context" in props
                    or not {"poses", "referencePoints", "assemblyPoses", "fixedNodeIds"} <= props.keys()):
                raise ValueError(f"Unexpected schema for {name}")

        def call(name, args, error=None):
            reply = send("tools/call", dict(name=name, arguments=args))
            text = reply["content"][0]["text"]
            if error and reply.get("isError") and text.rsplit(": ", 1)[-1] == error:
                return
            if error or reply.get("isError"):
                raise ValueError(f"{name} expected {error}, got {text[:160]}")
            return json.loads(text)

        preview = call("preview_machine_layout", shared)
        fixed = job["fixedNodeIds"]
        for sample in load(EXAMPLE / "reference-points.json"):
            ref = sample["referencePoints"]
            _, expected, base = verify_case(preview, job, sample, example)
            args = dict(shared, referencePoints=ref, assemblyPoses=assembly, fixedNodeIds=fixed)
            reference = dict(units="mm", axisY=sample["workpieceBase"], toolBase=[0, 0, 0],
                             workpieceBase=sample["workpieceBase"])
            result = call(LOCAL, args)
            if (result["schema"] != "mm.assembly-local-poses/1" or result["reference"] != reference
                    or result["poses"] != expected or result["diagnostics"]
                    or result["geometryChecked"] or result["kinematicsChecked"]):
                raise ValueError("Unexpected localization result")
            reordered = dict(expected, placements=expected["placements"][::-1])
            if call(LOCAL, dict(args, poses=reordered)) != result:
                raise ValueError("Explicit local poses changed the output")
            checked = dict(args, poses=reordered, allowEmptyAxes=["X"],
                           card=dict(image="Preview.bmp", sha256=digest))
            report = call(CHECK, checked)
            if (not report["inputsAccepted"] or report["blockers"] or report["reference"] != reference
                    or report["card"]["sha256"] != digest or report["kinematicsChecked"] or report["chChecked"]):
                raise ValueError("Unexpected preflight")
            for row, route, p in zip(report["assignments"], job["expected"], expected["placements"], strict=True):
                if (any(row[k] != route[k] for k in ("nodeId", "target", "image", "fixedId"))
                        or row["matrixRowMajor"] != p["matrixRowMajor"]
                        or row["status"] != ("EMPTY_AXIS" if route["nodeId"] == "/Items/2" else "ok")):
                    raise ValueError("Unexpected assignment")
            if call(CHECK, dict(checked, allowEmptyAxes=[]))["blockers"] != ["EMPTY_MESH"]:
                raise ValueError("Empty X accepted without explicit permission")
            for key in ("referencePoints", "assemblyPoses"):
                call(CHECK, {k: v for k, v in checked.items() if k != key}, "REFERENCE_PAIR_REQUIRED")

            old = call("localize_milling_poses", dict(shared, fixedNodeIds=fixed, basePoses=base))["poses"]
            twice = deepcopy(expected)
            z = twice["placements"][2]["matrixRowMajor"]
            z[3:12:4] = sub(z[3:12:4], ref["spindleFace"])
            if sample["comment"] == "7696807054":
                if z[3:12:4] != [-110, 31, -505] or transform(z, (2, 3, 5)) != (-113, 33, -500):
                    raise ValueError("Independent double-shift control")
            changed = deepcopy(expected)
            m = changed["placements"][2]["matrixRowMajor"]
            m[0], m[1], m[4], m[5] = 1, 0, 0, 1
            empty = deepcopy(expected)
            empty["placements"][5]["matrixRowMajor"][3] += 1
            for name, request in ((LOCAL, args), (CHECK, checked)):
                for wrong in (twice, old, changed, empty):
                    call(name, dict(request, poses=wrong), "REFERENCE_CONFLICT")
                call(name, dict(request, fixedNodeIds=[]), "TARGET_REUSED")
                call(name, dict(request, referencePoints=None), "REFERENCE_FORMAT")
                call(name, dict(request, assemblyPoses=None), "POSE_FORMAT")
                call(name, dict(request, assemblyPoses=base), "POSE_FRAME")
                call(name, dict(request, referencePoints=dict(ref, units="in")), "REFERENCE_FORMAT")
                for key in ("referencePoints", "assemblyPoses"):
                    dumps = json.dumps
                    wire = '{"units":"mm",' + dumps(args[key])[1:]
                    with patch("verify_exchange.json.dumps", side_effect=lambda obj: dumps(obj).replace('"DUP"', wire)):
                        call(name, dict(request, **{key: "DUP"}),
                             "REFERENCE_FORMAT" if key == "referencePoints" else "POSE_FORMAT")
                manifest.write_bytes(original + b" ")
                try:
                    call(name, dict(request, referencePoints={}, assemblyPoses={}), "LAYOUT_MANIFEST_MISMATCH")
                finally:
                    manifest.write_bytes(original)
            call(LOCAL, dict(args, poses=None), "POSE_FORMAT")
            if call(LOCAL, args) != result or call(CHECK, checked) != report:
                raise ValueError("Recovery changed output")
            print(sample["comment"], "8 poses, 5 Fixed, empty X, BMP, conflicts, pin and recovery verified")

        # Geometry is optional for localization. Local conflicts must precede any OSD inspection.
        (manifest.parent / "images/head.osd").unlink()
        if call(LOCAL, args) != result:
            raise ValueError("Localization depends on images")
        call(CHECK, dict(checked, poses=twice), "REFERENCE_CONFLICT")
        if "MODEL_UNAVAILABLE" not in call(CHECK, checked)["blockers"]:
            raise ValueError("Missing OSD was accepted")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path)
    args = parser.parse_args()
    verify(args.server.resolve(strict=True), args.installation.resolve(strict=True))
