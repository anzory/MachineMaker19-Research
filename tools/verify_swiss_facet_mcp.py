"""Verify read-only Swiss placements of synthetic STEP facets over MCP stdio."""

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from step_pair import step_assembly
from verify_base_points import saved_points
from verify_layout import compare
from verify_step_facet_package_mcp import MANIFEST, call, digest, expected_package, occurrence_ids
from verify_step_facets_mcp import leaf_facets, synthetic_distinct
from verify_step_geometry_mcp import inventory, unchanged
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_placements_mcp import SCALES, pair, twin
from verify_swiss_local_reference import inverse_pose
from verify_swiss_manual_b_mcp import IDENTITY, check_matrix, check_number, multiply, rotate_about_center, setup
from verify_swiss_placements_mcp import check_point, transform_point
from verify_swiss_step_mcp import ASSEMBLY_TO_X1


TOOL = "preview_swiss_facet_placements"
FRAME = dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1)
POSE_GROUPS = (
    (setup(0, 0), setup(90, 0), setup(0, 90), setup(45, 45), setup(12.5, 73.75)),
    (setup(0, 0, 23.75, [-8.75, 43.5, -11.125]),
     setup(68.25, 15, 23.75, [-8.75, 43.5, -11.125])),
)


def fixtures(unit, scale):
    parts = leaf_facets(pair(scale))
    yield "Pair", step_assembly(unit), 12, occurrence_ids(parts), parts
    for order in ("CD", "DC"):
        placements = twin(scale, order)
        parts = leaf_facets(placements)
        yield (f"Twin-{order}", step_assembly(unit, nested=True, reverse_root=order == "DC"),
               80, occurrence_ids(entry for entry, _, _ in placements), parts)
    raw, parts = synthetic_distinct(scale, unit)
    yield "pair-distinct", raw, 12, occurrence_ids(parts), parts

    if unit == "mm":
        # This translation survives the facet precision limit but changes in float32.
        pair_placements = pair(scale)
        entry, matrix, points = pair_placements[0]
        pair_placements[0] = entry, matrix, [(x + 0.1, y, z) for x, y, z in points]
        parts = leaf_facets(pair_placements)
        raw = step_assembly(unit).replace(b"(10.0,20.0,30.0)", b"(10.1,20.0,30.0)")
        yield "fractional", raw, 12, occurrence_ids(parts), parts


def verify_preview(result, request, nodes, images, files, label):
    rows = result.pop("placements")
    value = request["setup"]
    angle = value["initialDeg"] - value["designDeg"]
    check_number(result.pop("effectiveDeg"), angle, f"{label}.effectiveDeg")
    compare(dict(schema="mm.swiss-facet-placements/1", template="Type A (X2 - Y)",
                 frame="X1", units="mm", sourceSha256=request["sourceSha256"],
                 manifestSha256=request["manifestSha256"],
                 triangleCount=sum(image["triangleCount"] for image in images),
                 converterRun=False, topologyChecked=False, camVerified=False,
                 motionChecked=False, chChecked=False), result, label)

    center = value["centerInX1Mm"]
    cx, cy, cz = center
    neutral_b = [0, 0, 1, cx, 0, 1, 0, cy, -1, 0, 0, cz, 0, 0, 0, 1]
    turn = rotate_about_center(angle, center)
    assembly = request["assemblyToX1"]["matrixRowMajor"]
    local_b = multiply(inverse_pose(neutral_b, label), assembly)
    branches = {binding["nodeId"]: binding["branch"] for binding in request["bindings"]}
    leaves = [node for node in nodes if node["model"] is not None]
    if not isinstance(rows, list) or len(rows) != len(leaves):
        raise ValueError(f"{label}: expected {len(leaves)} occurrence placements")
    stable = {}
    for row, node, image in zip(rows, leaves, images, strict=True):
        node_id = node["nodeId"]
        branch = branches[node_id]
        fixed = branch == "fixed"
        name = f"{label}/{node_id}"
        parent = row.pop("parentToX1RowMajor")
        local = row.pop("localMatrixRowMajor")
        matrix = row.pop("matrixRowMajor")
        points = row.pop("points")
        compare(dict(path=node["path"], nodeId=node_id, model=node["model"], sha256=image["sha256"],
                     branch=branch, parentId="AxisX1" if fixed else "AxisB"), row, name)
        check_matrix(parent, IDENTITY if fixed else multiply(turn, neutral_b), f"{name}.parent")
        check_matrix(local, assembly if fixed else local_b, f"{name}.local")
        check_matrix(matrix, assembly if fixed else multiply(turn, assembly), f"{name}.matrix")
        check_matrix(matrix, multiply(parent, local), f"{name}.reconstructed")

        # Read the float32 vertices from the independent OSD bytes, including shared vertices.
        vertices = saved_points(files[node["model"]], [])
        if not isinstance(points, list) or len(points) != 3 * image["triangleCount"]:
            raise ValueError(f"{name}: expected three vertices per triangle")
        for index, (actual, vertex) in enumerate(zip(points, vertices, strict=True)):
            if not isinstance(actual, list) or len(actual) != 3:
                raise ValueError(f"{name}.points[{index}]: expected three coordinates")
            neutral = transform_point(assembly, vertex)
            expected = neutral if fixed else transform_point(turn, neutral)
            check_point(actual, expected, f"{name}.points[{index}]")
        stable[node_id] = (parent, local, matrix, points) if fixed else local
    return stable


def verify_errors(invoke, request, stale):
    first, second = request["bindings"]
    pose = request["assemblyToX1"]
    value = request["setup"]
    for field in ("sourceSha256", "manifestSha256"):
        for invalid in (request[field].upper(), request[field][:-1], "g" + request[field][1:]):
            invoke(dict(request, **{field: invalid}), "STEP_DIGEST_FORMAT")
    for changes, error in (
        (dict(sourceSha256=stale["sourceSha256"]), "STEP_DIGEST_MISMATCH"),
        (dict(manifestSha256=stale["manifestSha256"]), "STEP_MANIFEST_MISMATCH"),
        (dict(sourceSha256=stale["sourceSha256"], bindings=[]), "STEP_DIGEST_MISMATCH"),
        (dict(manifestSha256=stale["manifestSha256"], bindings=[]), "STEP_MANIFEST_MISMATCH"),
        (dict(setup=dict(value, designDeg=True)), "SWISS_B_FORMAT"),
        (dict(setup=dict(value, initialDeg=91)), "SWISS_B_RANGE"),
        (dict(assemblyToX1=[]), "POSE_FORMAT"),
        (dict(assemblyToX1=dict(pose, frame="x1")), "POSE_FRAME"),
        (dict(assemblyToX1=dict(pose, units="inch")), "POSE_UNITS"),
        (dict(assemblyToX1=dict(pose, matrixRowMajor=ASSEMBLY_TO_X1[:-1])), "POSE_MATRIX"),
        (dict(assemblyToX1=dict(pose, matrixRowMajor=[0] * 16)), "POSE_MATRIX"),
        (dict(bindings={}), "POSE_FORMAT"),
        (dict(bindings=[dict(first, branch="Rotating"), second]), "SWISS_B_BRANCH"),
        (dict(bindings=[dict(first, nodeId="/Items/999"), second]), "POSE_SOURCE"),
        (dict(bindings=[first, first]), "POSE_DUPLICATE"),
        (dict(bindings=[second]), "POSE_INCOMPLETE"),
    ):
        invoke(dict(request, **changes), error)


def verify_version(server, version, root):
    workdir, scratch = root / "STEP inputs", root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    cases = {}
    for unit, scale in SCALES.items():
        for kind, raw, definition, occurrences, parts in fixtures(unit, scale):
            source = workdir / f"private-{kind}-{unit}.step"
            source.write_bytes(raw)
            source_hash = digest(raw)
            files, nodes, images = expected_package(source_hash, definition, occurrences, parts)
            branches = ("fixed", "rotating", "rotating") if kind == "pair-distinct" else ("fixed", "rotating")
            bindings = [dict(nodeId=node["nodeId"], branch=branches[index % len(branches)])
                        for index, node in enumerate(node for node in nodes if node["model"] is not None)]
            request = dict(path=str(source), sourceSha256=source_hash, manifestSha256=digest(files[MANIFEST]),
                           setup=POSE_GROUPS[0][0], assemblyToX1=FRAME, bindings=bindings)
            cases[unit, kind] = request, (nodes, images, files)

    before = inventory(root)
    with stdio_session(server, installation, workdir, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == TOOL]
        schema = tool["inputSchema"]
        fields = {"path", "sourceSha256", "manifestSha256", "setup", "assemblyToX1", "bindings"}
        if (tool.get("annotations", {}).get("readOnlyHint") is not True
                or set(schema["required"]) != fields or set(schema["properties"]) != fields):
            raise ValueError(f"Unexpected {TOOL} schema or annotations")

        def invoke(request, error=None):
            result = call(send, TOOL, request, error)
            unchanged(root, before)
            return result

        for (unit, kind), (request, oracle) in cases.items():
            label = f"{unit}/{kind}"
            for poses in POSE_GROUPS:
                baseline = None
                for value in poses:
                    posed = dict(request, setup=value)
                    result = invoke(posed)
                    reversed_result = invoke(dict(posed, bindings=posed["bindings"][::-1]))
                    compare(result, reversed_result, f"{label}.reversedBindings")
                    stable = verify_preview(result, posed, *oracle, f"{label}/{value}")
                    if baseline is None:
                        baseline = stable
                    else:
                        compare(baseline, stable, f"{label}.fixedAndLocal")

        for unit in SCALES:
            cd, _ = cases[unit, "Twin-CD"]
            dc, _ = cases[unit, "Twin-DC"]
            for request, other in ((cd, dc), (dc, cd)):
                invoke(dict(request, manifestSha256=other["manifestSha256"]), "STEP_MANIFEST_MISMATCH")
        request, oracle = cases["mm", "Pair"]
        verify_errors(invoke, request, cases["mm", "fractional"][0])
        swapped = dict(request, bindings=[dict(b, branch=other) for b, other in
                                          zip(request["bindings"], ("rotating", "fixed"), strict=True)],
                       setup=setup(90, 0))
        verify_preview(invoke(swapped), swapped, *oracle, "Pair swapped branches")
        verify_preview(invoke(request), request, *oracle, "Pair after rejections")

    unchanged(root, before)
    print(version, len(cases), "synthetic Swiss facet inputs verified without filesystem changes")


def main(server, version=None):
    with TemporaryDirectory(prefix="mm-swiss-facet-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
