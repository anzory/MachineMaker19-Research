"""Verify localized Swiss STEP OSD images and their cleanup over MCP stdio."""
import argparse
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from step_confirmation import digest
from step_pair import step_assembly
from verify_base_points import saved_points
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_confirmation_mcp import confirm
from verify_step_fixed_pin import call
from verify_step_geometry_mcp import expected_geometry, inspect, inventory, unchanged
from verify_step_import_mcp import import_step, read_package, stdio_session
from verify_step_units import SCALES
from verify_swiss_local_reference import reference
from verify_swiss_manual_b_mcp import CENTER, check_matrix, setup
from verify_swiss_placements_mcp import check_point, transform_point
from verify_swiss_step_local_mcp import LOCAL
from verify_swiss_step_mcp import ASSEMBLY_TO_X1


TOOL = "create_swiss_step_images"
MATRIX_SIZE = struct.calcsize("<16d")


def check_rejections(send, root, request, receipt, source_model):
    first, *rest = request["bindings"]
    before = inventory(root)
    for changes, error in (
        (dict(manifestSha256=receipt["manifestSha256"]), "STEP_MANIFEST_MISMATCH"),
        (dict(path=receipt["manifestPath"]), "STEP_CONFIRMATION_REQUIRED"),
        (dict(bindings=[dict(first, branch="Rotating"), *rest]), "SWISS_B_BRANCH"),
        (dict(bindings=[dict(first, nodeId="unrecognized-part"), *rest]), "POSE_SOURCE"),
        (dict(bindings=[first, dict(rest[0], nodeId=first["nodeId"]), *rest[1:]]), "POSE_DUPLICATE"),
        (dict(bindings=rest), "POSE_INCOMPLETE"),
    ):
        for tool in (LOCAL, TOOL):
            call(send, tool, dict(request, **changes), error)
            unchanged(root, before)

    raw = source_model.read_bytes()
    source_model.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    try:
        tampered = inventory(root)
        call(send, TOOL, request, "OSD_DIGEST_MISMATCH")
        unchanged(root, tampered)
    finally:
        source_model.write_bytes(raw)
    unchanged(root, before)


def check_images(send, root, scratch, request, receipt, leaves, models, rotating):
    files_before, paths_before = inventory(root)
    result = call(send, TOOL, request)
    rows = result.pop("images")
    directory = Path(result["directory"])
    if (not directory.is_absolute() or directory.parent != scratch
            or directory.relative_to(root) in paths_before
            or directory.resolve(strict=True) != directory or not directory.is_dir()):
        raise ValueError(f"Unexpected image directory: {directory}")
    compare(dict(schema="mm.swiss-step-images/1", template="Type A (X2 - Y)", units="mm",
                 sourceSha256=receipt["sourceSha256"], manifestSha256=request["manifestSha256"],
                 directory=str(directory), temporary=True, camVerified=False,
                 motionChecked=False, chChecked=False), result)
    if not isinstance(rows, list):
        raise ValueError("Expected an array of image records")

    branches = {row["nodeId"]: row["branch"] for row in request["bindings"]}
    images = {}
    for row, leaf in zip(rows, leaves, strict=True):
        node_id, name = leaf["id"], leaf["model"]
        branch = branches[node_id]
        fixed = branch == "fixed"
        matrix = row.pop("localMatrixRowMajor")
        wanted = ASSEMBLY_TO_X1 if fixed else rotating
        check_matrix(matrix, wanted, f"{node_id} local matrix")
        path = directory / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Expected a regular OSD image: {path}")
        source = models[name]
        saved = path.read_bytes()
        compare(dict(nodeId=node_id, branch=branch, parentId="AxisX1" if fixed else "AxisB",
                     model=name, sourceOsdSha256=digest(source), sha256=digest(saved)), row)
        _, _, source_offset = split_pose(source)
        _, saved_pose, saved_offset = split_pose(saved)
        if (source_offset is None or saved_offset != source_offset
                or saved[:source_offset] != source[:source_offset]
                or saved[source_offset + MATRIX_SIZE:] != source[source_offset + MATRIX_SIZE:]):
            raise ValueError(f"Changed bytes outside the matrix payload: {path}")
        check_matrix(saved_pose, matrix, f"{node_id} stored matrix")
        loaded = call(send, "inspect_osd", dict(path=str(path)))["matrixRowMajor"]
        check_matrix(loaded, wanted, f"{node_id} inspected matrix")
        images[name] = saved

    new_files = {(directory / name).relative_to(root).as_posix(): digest(raw)
                 for name, raw in images.items()}
    relative_directory = directory.relative_to(root)
    new_paths = {relative_directory} | {relative_directory / name for name in images}
    for tool in (LOCAL, TOOL, "preview_swiss_step_placements"):
        call(send, tool, dict(request, path=str(directory / "pair.mm.json")), "STEP_CONFIRMATION_REQUIRED")
    call(send, "inspect_step_geometry", dict(path=str(directory / "pair.mm.json"),
         manifestSha256=request["manifestSha256"]), "STEP_IMPORT_REQUIRED")
    unchanged(root, (files_before | new_files, paths_before | new_paths))
    return directory, images


def check_pair_edge(source, saved, parent, angle):
    # Independent control from @anzory, Research PR 1, issuecomment-7703725396.
    expected = {0: (-0.5, -31.25, 87.75), 45: (-0.5, -64.847980, 68.862698),
                90: (-0.5, -75.25, 31.75)}
    points = dict(zip(saved_points(source, []), saved_points(saved, []), strict=True))
    start, end = points[-14, 9, 44], points[-14, 9, 55]
    check_point(start, (-39, -6, -13), "AxisB edge start")
    check_point(end, (-50, -6, -13), "AxisB edge end")
    world = transform_point(parent, end)
    if tuple(round(v, 6) for v in world) != expected[angle]:
        raise ValueError(f"Unexpected X1 endpoint at {angle} degrees: {world}")
    if angle == 90:
        edge = tuple(b-a for a, b in zip(transform_point(parent, start), world, strict=True))
        check_point(edge, (0, -11, 0), "X1 edge at 90 degrees")
        # Negative control: apply Ry before Rz instead of Rz before Ry.
        x, y, z = end
        wrong = tuple(c+v for c, v in zip(CENTER, (-y, z, -x), strict=True))
        check_point(wrong, (18.5, -38.25, 87.75), "swapped rotations")


def prepare_cleanup(send, saved, outputs, images):
    _, edited, old = outputs
    name_to_modify = next(iter(images))
    modified = edited / name_to_modify
    raw = modified.read_bytes()
    _, _, offset = split_pose(raw)
    changed = bytearray(raw)
    struct.pack_into("<d", changed, offset + 12 * 8, 314.25)
    if changed == raw:
        raise ValueError("Expected a different image matrix for the cleanup test")
    modified.write_bytes(changed)
    foreign = edited / "foreign.txt"
    foreign.write_bytes(b"Untracked content")

    moved = old.rename(saved / old.name)
    for name, expected in images.items():
        path = moved / name
        if path.read_bytes() != expected:
            raise ValueError(f"Relocated image changed: {path}")
        _, matrix, _ = split_pose(expected)
        loaded = call(send, "inspect_osd", dict(path=str(path)))["matrixRowMajor"]
        check_matrix(loaded, matrix, f"{path} relocated matrix")

    # Recreate an original pathname with identical bytes in a different directory.
    replacement = old / name_to_modify
    replacement.parent.mkdir(parents=True)
    replacement.write_bytes(images[name_to_modify])
    return modified, foreign, replacement


def verify_case(server, version, root, order, unit):
    work, scratch, saved = (root / name for name in ("STEP inputs", "server temp", "saved"))
    for folder in (work, scratch, saved):
        folder.mkdir(parents=True)
    source = step_assembly(unit, nested=order != "Pair", reverse_root=order == "DC")
    source_path = work / f"{order}-{unit}.step"
    source_path.write_bytes(source)
    before_inputs = inventory(work)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    parents, rotating = reference(version)

    with stdio_session(server, installation, work, scratch) as send:
        schemas = {tool["name"]: tool["inputSchema"] for tool in send("tools/list", {})["tools"]}
        keys = {"path", "manifestSha256", "setup", "assemblyToX1", "bindings"}
        schema = schemas[TOOL]
        if set(schema["required"]) != keys or set(schema["properties"]) != keys:
            raise ValueError(f"Unexpected image tool arguments: {schema}")
        compare(schemas[LOCAL]["properties"], schema["properties"])

        receipt = import_step(send, source_path, digest(source))
        original, manifest, models = read_package(receipt, scratch, source, version, order)
        geometry = expected_geometry(receipt, manifest, models, version, order, SCALES[unit])
        inspect(send, dict(path=str(original), manifestSha256=receipt["manifestSha256"]), geometry)
        allocated = {original.parent}
        confirmed, pin = confirm(send, receipt, snapshot(original.parent), scratch, allocated)
        leaves = [node for node in manifest["nodes"] if node["model"] is not None]
        bindings = [dict(nodeId=node["id"], branch=("fixed", "rotating")[index % 2])
                    for index, node in enumerate(leaves)]
        request = dict(path=str(confirmed), manifestSha256=pin, setup=setup(0, 0), bindings=bindings[::-1],
                       assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1))
        check_rejections(send, root, request, receipt, confirmed.parent / leaves[0]["model"])

        outputs, baseline = [], None
        for angle in (0, 45, 90):
            directory, images = check_images(send, root, scratch, dict(request, setup=setup(angle, 0)),
                                             receipt, leaves, models, rotating)
            if (order, unit) == ("Pair", "mm"):
                name = leaves[1]["model"]
                check_pair_edge(models[name], images[name], parents[angle, 0], angle)
            if baseline is not None and images != baseline:
                raise ValueError(f"Image bytes changed at B={angle}")
            baseline = images
            outputs.append(directory)
        clean, edited, old = outputs
        modified, foreign, replacement = prepare_cleanup(send, saved, outputs, images)
        survivors = {p: p.read_bytes() for p in (modified, foreign, replacement)}
        before_move = inventory(saved)

    if clean.exists() or any(folder.exists() for folder in allocated):
        raise ValueError("An unchanged image package or input package survived EOF")
    if set(scratch.iterdir()) != {edited, old} or {
            p for p in scratch.rglob("*") if p.is_file()} != set(survivors):
        raise ValueError("EOF left managed files or removed untracked files")
    if any(path.read_bytes() != raw for path, raw in survivors.items()):
        raise ValueError("A changed, foreign or replacement image was altered at EOF")
    unchanged(saved, before_move)
    unchanged(work, before_inputs)
    return len(images)


def verify(server, version, root):
    models = sum(verify_case(server, version, root / f"{order}-{unit}", order, unit)
                 for order in ("Pair", "CD", "DC") for unit in SCALES)
    print(version, models, "Swiss STEP images at 0/45/90 degrees, rejections, relocation and EOF verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=["19", "20"])
    options = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-images-") as temp:
        verify(options.server.resolve(strict=True), options.version, Path(temp).resolve())
