"""Verify merged Swiss facet images and their lifetime over MCP stdio."""

import argparse
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from verify_base_points import saved_points
from verify_layout import compare
from verify_step_facet_images_mcp import many_occurrences
from verify_step_facet_package_mcp import MANIFEST, call, digest, expected_package, occurrence_ids
from verify_step_geometry_mcp import inventory, unchanged
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_placements_mcp import SCALES
from verify_swiss_facet_mcp import FRAME, POSE_GROUPS, fixtures, verify_errors
from verify_swiss_manual_b_mcp import check_matrix, check_number
from verify_swiss_placements_mcp import check_point, transform_point


TOOL = "create_swiss_facet_images"
PARENTS = {"fixed": "AxisX1", "rotating": "AxisB"}
LIMIT = 64


def local_matrices(request):
    assembly = list(map(float, request["assemblyToX1"]["matrixRowMajor"]))
    cx, cy, cz = request["setup"]["centerInX1Mm"]
    # AxisB neutral coordinates are (-Z, Y, X) after subtracting the center.
    # Negation must preserve the sign bit of matrix zeroes in the OSD stream.
    rotating = [
        -assembly[8], -assembly[9], -assembly[10], cz - assembly[11],
        assembly[4], assembly[5], assembly[6], assembly[7] - cy,
        assembly[0], assembly[1], assembly[2], assembly[3] - cx,
        0.0, 0.0, 0.0, 1.0,
    ]
    return {"fixed": assembly, "rotating": rotating}


def expected_images(request, files, nodes, source_images):
    branches = {binding["nodeId"]: binding["branch"] for binding in request["bindings"]}
    payloads = {branch: [] for branch in PARENTS}
    counts = dict.fromkeys(PARENTS, 0)
    occurrences = []
    leaves = [node for node in nodes if node["model"] is not None]
    stream_header = struct.pack("<101pi", b"OpenGL stream file (version 2.00)", 2)
    begin = struct.pack("<Bi", 0, 4)
    payload_offset = len(stream_header) + struct.calcsize("<B16d") + len(begin)
    for node, source_image in zip(leaves, source_images, strict=True):
        branch = branches[node["nodeId"]]
        filename = PARENTS[branch] + ".osd"
        count = source_image["triangleCount"]
        occurrences.append(dict(path=node["path"], nodeId=node["nodeId"], model=node["model"],
                                sourceImageSha256=source_image["sha256"], branch=branch, file=filename,
                                firstTriangle=counts[branch], triangleCount=count))
        counts[branch] += count
        # The independent package oracle already encodes every source normal and vertex.
        payloads[branch].append(files[node["model"]][payload_offset:-1])

    matrices = local_matrices(request)
    images, contents = [], {}
    for branch, parent in PARENTS.items():
        if not payloads[branch]:
            continue
        matrix = matrices[branch]
        columns = [matrix[row * 4 + col] for col in range(4) for row in range(4)]
        raw = stream_header + struct.pack("<B16d", 7, *columns) + begin + b"".join(payloads[branch]) + b"\x01"
        filename = parent + ".osd"
        contents[filename] = raw
        images.append(dict(branch=branch, parentId=parent, file=filename, sha256=digest(raw),
                           size=len(raw), triangleCount=counts[branch], localMatrixRowMajor=matrix))
    return images, occurrences, contents


def verify_report(report, request, oracle, scratch, label):
    directory = Path(report["directory"])
    if (not directory.is_absolute() or scratch not in directory.parents
            or directory.resolve(strict=True) != directory or not directory.is_dir()):
        raise ValueError(f"{label}: expected an absolute regular temporary output directory")

    expected, occurrences, contents = expected_images(request, *oracle)
    setup = request["setup"]
    effective = setup["initialDeg"] - setup["designDeg"]
    metadata = dict(report)
    check_number(metadata.pop("effectiveDeg"), effective, f"{label}.effectiveDeg")
    compare(occurrences, metadata.pop("occurrences"), f"{label}.occurrences")
    actual = metadata.pop("images")
    if not isinstance(actual, list) or len(actual) != len(expected):
        raise ValueError(f"{label}: expected one image per nonempty branch")
    for index, (row, image) in enumerate(zip(actual, expected, strict=True)):
        name = f"{label}.images[{index}]"
        row, image = dict(row), dict(image)
        check_matrix(row.pop("localMatrixRowMajor"), image.pop("localMatrixRowMajor"), f"{name}.localMatrix")
        compare(image, row, name)
    compare(dict(schema="mm.swiss-facet-images/1", template="Type A (X2 - Y)", units="mm",
                 sourceSha256=request["sourceSha256"], manifestSha256=request["manifestSha256"],
                 triangleCount=sum(image["triangleCount"] for image in expected), temporary=True,
                 directory=str(directory), converterRun=False, topologyChecked=False, camVerified=False,
                 motionChecked=False, chChecked=False), metadata, label)

    if {entry.name for entry in directory.iterdir()} != set(contents):
        raise ValueError(f"{label}: unexpected directory entries")
    for name, raw in contents.items():
        path = directory / name
        if path.resolve(strict=True) != path or not path.is_file() or path.read_bytes() != raw:
            raise ValueError(f"{label}: incorrect merged OSD bytes in {name}")
    return directory, contents


def check_distinct_points(report):
    # Independent reference, Research #1 comment 7707889018. The first
    # triangle on [186] has point IDs 133, 134, 135 in this order.
    directory = Path(report["directory"])
    fixed = saved_points((directory / "AxisX1.osd").read_bytes(), [])
    rotating = saved_points((directory / "AxisB.osd").read_bytes(), [])
    start = report["occurrences"][2]["firstTriangle"] * 3
    check_point(rotating[start], (-17, 60, -15), "133 in AxisB")
    if (-20.5, -6.25, 65.75) not in fixed:
        raise ValueError("Missing fixed vertex 34")
    for sign, expected in ((1, [(-2.5, -42.25, 97.75), (7.5, -42.25, 83.75)]),
                           (-1, [(-2.5, -8.25, -22.25), (7.5, -8.25, -8.25)])):
        axis = [0, 0, 1, 12.5, sign, 0, 0, -25.25, 0, sign, 0, 37.75, 0, 0, 0, 1]
        for i, point in enumerate(expected):
            check_point(transform_point(axis, rotating[start + i]), point, f"{133 + i} in X1 at {90 * sign}")


def verify_version(server, version, root):
    workdir, scratch = root / "STEP inputs", root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    cases, outputs = {}, []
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
            cases[unit, kind] = request, (files, nodes, images)

    large, parts = many_occurrences(256)
    large_path = workdir / "large.step"
    large_path.write_bytes(large)
    large_oracle = expected_package(digest(large), 12, occurrence_ids(parts), parts)
    inputs = inventory(workdir)
    with stdio_session(server, installation, workdir, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == TOOL]
        schema = tool["inputSchema"]
        fields = {"path", "sourceSha256", "manifestSha256", "setup", "assemblyToX1", "bindings"}
        if (tool.get("annotations", {}).get("readOnlyHint") is not False
                or set(schema["required"]) != fields or set(schema["properties"]) != fields):
            raise ValueError(f"Unexpected {TOOL} schema or annotations")

        def invoke(request, error=None, *, oracle=None, label=None):
            before = inventory(root)
            report = call(send, TOOL, request, error)
            if error is not None:
                unchanged(root, before)
                return None
            directory, contents = verify_report(report, request, oracle, scratch, label)
            _, paths_before = before
            after = inventory(root)
            _, paths_after = after
            added = {directory, *directory.iterdir()}
            added.update(parent for parent in directory.parents if scratch in parent.parents)
            relative = {path.relative_to(root) for path in added}
            if directory.relative_to(root) in paths_before or paths_after != paths_before | relative:
                raise ValueError(f"{label}: reused an output directory or wrote unexpected paths")
            snapshots_before, _ = before
            snapshots_after, _ = after
            if any(snapshots_after.get(path) != value for path, value in snapshots_before.items()):
                raise ValueError(f"{label}: changed pre-existing files")
            outputs.append((directory, contents))
            return report

        for (unit, kind), (request, oracle) in cases.items():
            label = f"{unit}/{kind}"
            baseline = invoke(request, oracle=oracle, label=label)
            if label == "mm/pair-distinct":
                check_distinct_points(baseline)
            reversed_result = invoke(dict(request, bindings=request["bindings"][::-1]),
                                     oracle=oracle, label=f"{label} reversed bindings")
            compare(dict(baseline, directory=""), dict(reversed_result, directory=""), f"{label}.bindingsOrder")
            angled = invoke(dict(request, setup=POSE_GROUPS[0][2]), oracle=oracle, label=f"{label} angle")
            compare(baseline["images"], angled["images"], f"{label}.angleInvariantImages")
            compare(baseline["occurrences"], angled["occurrences"], f"{label}.angleInvariantOccurrences")
            centered = invoke(dict(request, setup=POSE_GROUPS[1][1]), oracle=oracle, label=f"{label} center")
            compare(baseline["images"][0], centered["images"][0], f"{label}.centerInvariantFixedImage")
            if baseline["images"][1]["sha256"] == centered["images"][1]["sha256"]:
                raise ValueError(f"{label}: rotation center did not change the AxisB image")

        for unit in SCALES:
            cd, _ = cases[unit, "Twin-CD"]
            dc, _ = cases[unit, "Twin-DC"]
            for request, other in ((cd, dc), (dc, cd)):
                invoke(dict(request, manifestSha256=other["manifestSha256"]), "STEP_MANIFEST_MISMATCH")
        request, oracle = cases["mm", "Pair"]
        verify_errors(invoke, request, cases["mm", "fractional"][0])
        for branch in PARENTS:
            single = dict(request, bindings=[dict(binding, branch=branch) for binding in request["bindings"]])
            invoke(single, oracle=oracle, label=f"Pair entirely {branch}")
        swapped = dict(request, bindings=[dict(binding, branch=branch) for binding, branch in
                                          zip(request["bindings"], ("rotating", "fixed"), strict=True)])
        invoke(swapped, oracle=oracle, label="Pair with rotating occurrence first")
        large_request = dict(request, path=str(large_path), sourceSha256=digest(large),
                             manifestSha256=digest(large_oracle[0][MANIFEST]),
                             bindings=[dict(nodeId=n["nodeId"], branch="rotating")
                                       for n in reversed(large_oracle[1]) if n["model"] is not None])
        invoke(large_request, oracle=large_oracle, label="256 occurrences in AxisB")
        for index in range(len(outputs), LIMIT):
            invoke(request, oracle=oracle, label=f"package {index + 1}")
        invoke(request, "STEP_FACET_LIMIT")

        first_directory, first_contents = outputs[0]
        second_directory, second_contents = outputs[1]
        original = first_directory / "AxisX1.osd"
        moved = root / "moved AxisX1.osd"
        original.rename(moved)
        replacement = second_directory / "AxisB.osd"
        displaced = root / "original AxisB.osd"
        replacement.rename(displaced)
        replacement.write_bytes(second_contents[replacement.name])

    kept = {moved: first_contents[original.name],
            displaced: second_contents[replacement.name], replacement: second_contents[replacement.name]}
    for path, raw in kept.items():
        if not path.is_file() or path.read_bytes() != raw:
            raise ValueError(f"EOF removed or changed a moved or replaced image: {path.name}")
    for directory, _ in outputs:
        expected = {path for path in kept if path.parent == directory}
        if expected and directory.is_dir() and set(directory.iterdir()) == expected:
            continue
        if expected or directory.exists():
            raise ValueError(f"Incorrect EOF cleanup of temporary image directory: {directory.name}")
    unchanged(workdir, inputs)
    print(version, len(outputs), "Swiss facet image sets verified with byte oracles and EOF cleanup")


def main(server, version=None):
    with TemporaryDirectory(prefix="mm-swiss-facet-images-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
