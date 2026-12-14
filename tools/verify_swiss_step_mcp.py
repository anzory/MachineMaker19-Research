"""Verify session-owned STEP placements for a Swiss manual B setup over MCP stdio."""
import argparse
import json
import math
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from step_confirmation import digest
from step_pair import step_assembly
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_step_confirmation_mcp import confirm
from verify_step_fixed_pin import call
from verify_step_geometry_mcp import expected_geometry, inspect, inventory, unchanged
from verify_step_import import summary_object
from verify_step_import_mcp import VERSIONS, import_step, read_package, stdio_session
from verify_step_units import SCALES
from verify_swiss_manual_b_mcp import check_matrix, check_number, setup


TOOL = "preview_swiss_step_placements"
ASSEMBLY_TO_X1 = [0, -1, 0, 8.5, 1, 0, 0, -17.25, 0, 0, 1, 32.75, 0, 0, 0, 1]
ANGLES = ((0, 0), (45, 0), (90, 0), (45, 45), (90, 90), (12.5, 73.75))


def verify_preview(send, arguments, geometry, label):
    reply = send("tools/call", dict(name=TOOL, arguments=arguments))
    content = reply["content"]
    if reply.get("isError") or len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"{label}: unexpected preview response: {str(content)[:160]}")
    actual = json.loads(content[0]["text"], object_pairs_hook=summary_object)
    if not isinstance(actual, dict) or not isinstance(actual.get("placements"), list):
        raise ValueError(f"{label}: missing placements")
    value = arguments["setup"]
    angle = value["initialDeg"] - value["designDeg"]
    check_number(actual.pop("effectiveDeg"), angle, f"{label}.effectiveDeg")
    placements = actual.pop("placements")
    compare(dict(schema="mm.swiss-step-placements/1", template="Type A (X2 - Y)",
                 frame="X1", units="mm", sourceSha256=geometry["sourceSha256"],
                 manifestSha256=arguments["manifestSha256"], camVerified=False,
                 motionChecked=False, chChecked=False), actual, label)

    branches = {row["nodeId"]: row["branch"] for row in arguments["bindings"]}
    theta = math.radians(angle)
    cosine, sine = math.cos(theta), math.sin(theta)
    _, center_y, center_z = value["centerInX1Mm"]
    for row, occurrence in zip(placements, geometry["occurrences"], strict=True):
        node_id = occurrence["nodeId"]
        branch = branches[node_id]
        name = f"{label}/{node_id}"
        matrix = row.pop("matrixRowMajor")
        points = row.pop("points")
        compare(dict(nodeId=node_id, model=occurrence["model"], sha256=occurrence["sha256"],
                     branch=branch), row, name)
        if branch == "fixed":
            expected_matrix = ASSEMBLY_TO_X1
        else:
            dy, dz = -17.25 - center_y, 32.75 - center_z
            expected_matrix = [
                0, -1, 0, 8.5,
                cosine, 0, -sine, center_y + cosine * dy - sine * dz,
                sine, 0, cosine, center_z + sine * dy + cosine * dz,
                0, 0, 0, 1,
            ]
        check_matrix(matrix, expected_matrix, f"{name}.matrixRowMajor")
        if not isinstance(points, list):
            raise ValueError(f"{name}: expected an array of points")
        # Compare points directly against the inspected OSD vertices. The returned
        # placement matrix is checked separately and never used as the point oracle.
        for index, (point, local) in enumerate(zip(points, occurrence["points"], strict=True)):
            u, v, w = local
            x, y, z = 8.5 - v, -17.25 + u, 32.75 + w
            if branch == "rotating":
                dy, dz = y - center_y, z - center_z
                y, z = center_y + cosine * dy - sine * dz, center_z + sine * dy + cosine * dz
            if not isinstance(point, list) or len(point) != 3:
                raise ValueError(f"{name}.points[{index}]: expected a three-coordinate array")
            for axis, received, wanted in zip("xyz", point, (x, y, z), strict=True):
                check_number(received, wanted, f"{name}.points[{index}].{axis}")


def verify_rejections(send, root, arguments, original, geometry):
    path = Path(arguments["path"])
    copied = copytree(path.parent, root / "copied confirmation") / path.name
    before = inventory(root)
    for bad_path in (copied, Path(original["manifestPath"])):
        call(send, TOOL, dict(arguments, path=str(bad_path)), "STEP_CONFIRMATION_REQUIRED")
    call(send, TOOL, dict(arguments, path=original["manifestPath"],
                          manifestSha256=original["manifestSha256"]), "STEP_CONFIRMATION_REQUIRED")
    call(send, TOOL, dict(arguments, manifestSha256=original["manifestSha256"]), "STEP_MANIFEST_MISMATCH")

    bindings = arguments["bindings"]
    first, *rest = bindings
    for invalid, code in (
        ([dict(first, branch="Rotating"), *rest], "SWISS_B_BRANCH"),
        ([dict(first, nodeId="unrecognized-part"), *rest], "POSE_SOURCE"),
        ([first, first, *rest[1:]], "POSE_DUPLICATE"),
        (rest, "POSE_INCOMPLETE"),
    ):
        call(send, TOOL, dict(arguments, bindings=invalid), code)
    unchanged(root, before)

    model_path = path.with_name(geometry["occurrences"][0]["model"])
    original_model = model_path.read_bytes()
    model_path.write_bytes(original_model[:-1] + bytes([original_model[-1] ^ 1]))
    try:
        tampered = inventory(root)
        call(send, TOOL, arguments, "OSD_DIGEST_MISMATCH")
        unchanged(root, tampered)
    finally:
        model_path.write_bytes(original_model)
    verify_preview(send, arguments, geometry, "after rejections")
    unchanged(root, before)
    return copied.parent, inventory(copied.parent)


def verify(server, version, root, *, check_local=None):
    work, scratch, foreign_scratch = (root / name for name in ("STEP inputs", "server temp", "foreign temp"))
    for folder in (work, scratch, foreign_scratch):
        folder.mkdir(parents=True)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {
        (unit, order): step_assembly(unit, nested=order != "Pair", reverse_root=order == "DC")
        for unit in SCALES for order in ("Pair", "CD", "DC")
    }
    inputs = {}
    for (unit, order), source in sources.items():
        path = work / f"{order}-{unit}.step"
        path.write_bytes(source)
        inputs[unit, order] = path
    before_inputs = inventory(work)

    allocated, cases = set(), {}
    with stdio_session(server, installation, work, scratch) as send:
        schema, = [tool["inputSchema"] for tool in send("tools/list", {})["tools"] if tool["name"] == TOOL]
        parameters = {"path", "manifestSha256", "setup", "assemblyToX1", "bindings"}
        if set(schema["required"]) != parameters or set(schema["properties"]) != parameters:
            raise ValueError(f"Unexpected Swiss STEP placements input schema: {schema}")

        for (unit, order), source_path in inputs.items():
            source = sources[unit, order]
            receipt = import_step(send, source_path, digest(source))
            path, manifest, models = read_package(receipt, scratch, source, version, order)
            if path.parent in allocated:
                raise ValueError(f"Imports shared a directory: {path.parent}")
            allocated.add(path.parent)
            geometry = expected_geometry(receipt, manifest, models, version, order, SCALES[unit])
            before = inventory(root)
            inspect(send, dict(path=str(path), manifestSha256=receipt["manifestSha256"]), geometry)
            unchanged(root, before)
            confirmed, new_pin = confirm(send, receipt, snapshot(path.parent), scratch, allocated)

            # Reverse the manifest order and alternate branches so bindings cannot
            # be treated as positional, even when two occurrences share a branch.
            bindings = [
                dict(nodeId=occurrence["nodeId"], branch=("fixed", "rotating")[index % 2])
                for index, occurrence in enumerate(geometry["occurrences"])
            ]
            arguments = dict(path=str(confirmed), manifestSha256=new_pin,
                             assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1),
                             bindings=bindings[::-1])
            before = inventory(root)
            for initial, design in ANGLES:
                verify_preview(send, dict(arguments, setup=setup(initial, design)), geometry,
                               f"{order}/{unit} at {initial}/{design}")
                unchanged(root, before)
            cases[unit, order] = dict(arguments, setup=setup(45, 0)), receipt, geometry

        # CD and DC reuse the same paths. Reject a saved pin even when all IDs still match.
        for unit in SCALES:
            cd, _, cd_geometry = cases[unit, "CD"]
            dc, _, dc_geometry = cases[unit, "DC"]
            if cd["bindings"] != dc["bindings"] or cd["manifestSha256"] == dc["manifestSha256"]:
                raise ValueError("Expected identical binding paths but distinct CD/DC pins")
            for args, other, expected in ((cd, dc, cd_geometry), (dc, cd, dc_geometry)):
                call(send, TOOL, dict(args, manifestSha256=other["manifestSha256"]), "STEP_MANIFEST_MISMATCH")
                # Reverse branch choices to ensure they are never inferred from occurrence names.
                swapped = [dict(b, branch="fixed" if b["branch"] == "rotating" else "rotating")
                           for b in args["bindings"]]
                verify_preview(send, dict(args, bindings=swapped), expected, f"{unit} swapped branches")

        if check_local is not None:
            before = inventory(root)
            check_local(send, cases)
            unchanged(root, before)

        arguments, original, geometry = cases["mm", "Pair"]
        copied, before_copy = verify_rejections(send, root, arguments, original, geometry)
        before = inventory(root)
        with stdio_session(server, installation, work, foreign_scratch) as foreign:
            call(foreign, TOOL, arguments, "STEP_CONFIRMATION_REQUIRED")
            unchanged(root, before)
        verify_preview(send, arguments, geometry, "after foreign session")
        unchanged(root, before)

    if any(folder.exists() for folder in allocated) or any(scratch.iterdir()) or any(foreign_scratch.iterdir()):
        raise ValueError("Temporary STEP packages or files survived EOF")
    unchanged(copied, before_copy)
    unchanged(work, before_inputs)
    print(version, f"{len(cases)} Swiss STEP fixtures, placement matrices, points, rejections and EOF verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, required=True)
    options = parser.parse_args()
    server = options.server.resolve(strict=True)
    with TemporaryDirectory(prefix="mm-swiss-step-mcp-") as temp:
        verify(server, options.version, Path(temp).resolve())
