"""Reconstruct X1 from stationary OSD copies using Swiss AxisX1 and AxisB as parents."""
import argparse
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from verify_base_points import saved_points
from verify_layout import compare
from verify_milling_worker import check_image, split_pose
from verify_step_fixed_pin import call
from verify_swiss_local_reference import reference
from verify_swiss_manual_b_mcp import IDENTITY, CENTER, check_matrix, check_number, multiply, rotate_about_center, setup
from verify_swiss_placements_mcp import check_point, transform_point
from verify_swiss_step_mcp import ANGLES, ASSEMBLY_TO_X1, TOOL as PREVIEW, verify


LOCAL = "localize_swiss_step_placements"


def local_copy(send, source, target, matrix):
    raw = source.read_bytes()
    body, _, offset = split_pose(raw)
    if offset is None:
        raise ValueError("Missing OSD matrix")
    copy = bytearray(raw)
    struct.pack_into("<16d", copy, offset, *(matrix[4*r+c] for c in range(4) for r in range(4)))
    with target.open("xb") as stream:
        stream.write(copy)
    loaded = call(send, "inspect_osd", dict(path=str(target)))["matrixRowMajor"]
    check_matrix(loaded, matrix, "MachineCore local pose")
    saved = target.read_bytes()
    if saved != copy or not check_image(saved, body, matrix):
        raise ValueError("Changed OSD outside the local matrix")
    return loaded, saved_points(raw, []), saved_points(saved, [])


def check_cases(send, cases, version, images):
    parents, local = reference(version)
    schema, = [t["inputSchema"] for t in send("tools/list", {})["tools"] if t["name"] == LOCAL]
    keys = {"path", "manifestSha256", "setup", "assemblyToX1", "bindings"}
    if set(schema["required"]) != keys or set(schema["properties"]) != keys:
        raise ValueError("Unexpected localization arguments")
    count, maximum = 0, 0
    for (unit, order), (args, receipt, geometry) in cases.items():
        call(send, LOCAL, dict(args, manifestSha256=receipt["manifestSha256"]), "STEP_MANIFEST_MISMATCH")
        call(send, LOCAL, dict(args, path=receipt["manifestPath"]), "STEP_CONFIRMATION_REQUIRED")
        call(send, LOCAL, dict(args, bindings=args["bindings"][1:]), "POSE_INCOMPLETE")
        bindings = {r["nodeId"]: r["branch"] for r in args["bindings"]}
        copies = {}
        for initial, design in ANGLES:
            request = dict(args, setup=setup(initial, design))
            result = call(send, LOCAL, request)
            placed = call(send, PREVIEW, request)["placements"]
            rows = result.pop("placements")
            check_number(result.pop("effectiveDeg"), initial-design, "effective angle")
            compare(dict(schema="mm.swiss-step-local/1", template="Type A (X2 - Y)", units="mm",
                         manifestSha256=args["manifestSha256"], sourceSha256=receipt["sourceSha256"],
                         camVerified=False, motionChecked=False, chChecked=False), result)
            parent_b = parents.get((initial, design))
            if parent_b is None:
                # The negative angle is calculated, not an additional MachineCore measurement.
                parent_b = multiply(rotate_about_center(initial-design, CENTER), parents[0, 0])
            for row, item, preview in zip(rows, geometry["occurrences"], placed, strict=True):
                key = item["nodeId"]
                fixed = bindings[key] == "fixed"
                parent = row.pop("parentToX1RowMajor")
                matrix = row.pop("localMatrixRowMajor")
                compare(dict(nodeId=key, model=item["model"], sha256=item["sha256"],
                             branch=bindings[key], parentId="AxisX1" if fixed else "AxisB"), row)
                check_matrix(parent, IDENTITY if fixed else parent_b, "parent in X1")
                check_matrix(matrix, ASSEMBLY_TO_X1 if fixed else local, "local attachment")
                if key not in copies:
                    source = Path(args["path"]).with_name(item["model"])
                    target = images / f"{unit}-{order}-{len(copies)}.osd"
                    copies[key] = (matrix, *local_copy(send, source, target, matrix))
                baseline, loaded, raw_points, local_points = copies[key]
                if matrix != baseline or preview["nodeId"] != key:
                    raise ValueError("Local pose or occurrence changed between angles")
                check_matrix(multiply(parent, loaded), preview["matrixRowMajor"], "reconstructed placement")
                lookup = {tuple(p): q for p, q in zip(item["points"], preview["points"], strict=True)}
                if len(raw_points) != item["surfaceVertices"] + item["lineVertices"]:
                    raise ValueError("Missing OSD vertices")
                for raw, point in zip(raw_points, local_points, strict=True):
                    actual = transform_point(parent, point)
                    wanted = lookup[raw]
                    check_point(actual, wanted, "X1 vertex")
                    maximum = max(maximum, *(abs(a-b) for a, b in zip(actual, wanted, strict=True)))
                    count += 1
    print(version, len(list(images.glob("*.osd"))), "local OSD copies,", count,
          "X1 vertices across six poses, max component error", maximum, "mm")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=["19", "20"])
    options = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-local-") as temp:
        root = Path(temp).resolve()
        images = root / "images"
        images.mkdir()
        verify(options.server.resolve(strict=True), options.version, root / "session",
               check_local=lambda send, cases: check_cases(send, cases, options.version, images))
