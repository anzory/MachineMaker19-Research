"""Prepare synthetic Swiss Pair images and their X1 preview points."""

import os
from pathlib import Path

from step_confirmation import digest
from step_pair import step_assembly
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_step_confirmation_mcp import confirm
from verify_step_fixed_pin import call
from verify_step_geometry_mcp import expected_geometry, inspect
from verify_step_import_mcp import VERSIONS, import_step, read_package, stdio_session
from verify_step_units import SCALES
from verify_swiss_local_reference import reference
from verify_swiss_manual_b_mcp import check_matrix, check_number, multiply, setup
from verify_swiss_placements_mcp import check_point, transform_point
from verify_swiss_step_images_mcp import check_images
from verify_swiss_step_mcp import ASSEMBLY_TO_X1, TOOL as PREVIEW


CASES = ((0, 0), (45, 0), (90, 0), (45, 45), (90, 90))


def prepare(server: Path, version: str, root: Path, reverse: bool = False):
    """Use a caller-owned empty private temp directory and return X1 points by angle and parent."""
    if version not in VERSIONS:
        raise ValueError(f"Unsupported fixture version: {version!r}")
    if not root.is_dir() or root.resolve(strict=True) != root.absolute() or any(root.iterdir()):
        raise ValueError(f"Expected an empty private temporary directory: {root}")
    root = root.resolve(strict=True)
    server = server.resolve(strict=True)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    parents, rotating = reference(version)

    work, scratch, inputs = (root / name for name in ("STEP inputs", "server temp", "inputs"))
    for folder in (work, scratch, inputs):
        folder.mkdir()
    source = step_assembly("mm")
    source_path = work / "Pair-mm.step"
    with source_path.open("xb") as file:
        file.write(source)

    expected_points = {}
    with stdio_session(server, installation, work, scratch) as send:
        receipt = import_step(send, source_path, digest(source))
        original, manifest, models = read_package(receipt, scratch, source, version, "Pair")
        geometry = expected_geometry(receipt, manifest, models, version, "Pair", SCALES["mm"])
        inspect(send, dict(path=str(original), manifestSha256=receipt["manifestSha256"]), geometry)
        confirmed, pin = confirm(send, receipt, snapshot(original.parent), scratch, {original.parent})

        leaves = [node for node in manifest["nodes"] if node["model"] is not None]
        branches = ("rotating", "fixed") if reverse else ("fixed", "rotating")
        bindings = [dict(nodeId=leaf["id"], branch=branch)
                    for leaf, branch in zip(leaves, branches, strict=True)]
        branch_by_id = {binding["nodeId"]: binding["branch"] for binding in bindings}
        parent_by_branch = {"fixed": "AxisX1", "rotating": "AxisB"}
        request = dict(path=str(confirmed), manifestSha256=pin, setup=setup(0, 0), bindings=bindings,
                       assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1))
        _, images = check_images(send, root, scratch, request, receipt, leaves, models, rotating)
        for leaf in leaves:
            parent = parent_by_branch[branch_by_id[leaf["id"]]]
            with (inputs / f"{parent}.osd").open("xb") as file:
                file.write(images[leaf["model"]])

        for angle, design in CASES:
            preview = call(send, PREVIEW, dict(request, setup=setup(angle, design)))
            placements = preview.pop("placements")
            check_number(preview.pop("effectiveDeg"), angle - design, "effectiveDeg")
            compare(dict(schema="mm.swiss-step-placements/1", template="Type A (X2 - Y)",
                         frame="X1", units="mm", sourceSha256=receipt["sourceSha256"],
                         manifestSha256=pin, camVerified=False, motionChecked=False,
                         chChecked=False), preview)

            matrices = {"fixed": ASSEMBLY_TO_X1, "rotating": multiply(parents[angle, design], rotating)}
            points_by_parent = {}
            for row, occurrence in zip(placements, geometry["occurrences"], strict=True):
                node_id = occurrence["nodeId"]
                branch = branch_by_id[node_id]
                matrix, points = row.pop("matrixRowMajor"), row.pop("points")
                compare(dict(nodeId=node_id, branch=branch, model=occurrence["model"],
                             sha256=occurrence["sha256"]), row)
                check_matrix(matrix, matrices[branch], f"{node_id} at {angle} degrees")
                for actual, local in zip(points, occurrence["points"], strict=True):
                    check_point(actual, transform_point(matrices[branch], local), node_id)
                points_by_parent[parent_by_branch[branch]] = [
                    list(point) for point in dict.fromkeys(map(tuple, points))
                ]
            expected_points[angle, design] = points_by_parent

    if any(scratch.iterdir()):
        raise ValueError("Temporary MCP artifacts survived EOF")
    return expected_points
