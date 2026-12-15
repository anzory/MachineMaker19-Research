"""Round-trip the pinned pair-distinct visual groups in a private Swiss MachineCore host."""
import argparse
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from swiss_facet_inputs import DEFAULT_BRANCHES, PINS, prepare
from swiss_pair_images import CASES
from verify_base_points import saved_points
from verify_milling_worker import split_pose
from verify_step_facet_package_mcp import digest
from verify_step_import_mcp import VERSIONS
from verify_swiss_manual_b_mcp import IDENTITY
from verify_swiss_pair_core import check_outputs, run_core
from verify_swiss_placements_mcp import check_point, transform_point


PATHS = ([68], [73], [186])


def check_inputs(root, inputs, pins=PINS):
    folder = root / "inputs"
    if set(inputs) != set(PINS) or set(pins) != set(PINS) or set(folder.iterdir()) != {
            folder / f"{parent}.osd" for parent in PINS}:
        raise ValueError("Unexpected Swiss input set")
    for parent, pin in pins.items():
        path = folder / f"{parent}.osd"
        if (path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1
                or digest(inputs[parent]) != pin or path.read_bytes() != inputs[parent]):
            raise ValueError(f"{parent}: unverified Swiss input")


def check_stages(pose, before, saved):
    if pose["ImageStages"] != dict(Before=before, AfterMachine=saved, AfterPath=saved, AfterLoad=saved):
        raise ValueError(f"{pose['File']}: unexpected image digests by stage {pose['ImageStages']}")


def preview_groups(occurrences, placements, branches=DEFAULT_BRANCHES):
    groups = {parent: [] for parent in PINS}
    for path, branch, row, preview in zip(PATHS, branches, occurrences, placements, strict=True):
        parent = {"fixed": "AxisX1", "rotating": "AxisB"}[branch]
        points = preview["points"]
        if (row["path"] != path or preview["path"] != path or row["nodeId"] != preview["nodeId"]
                or row["file"] != f"{parent}.osd" or preview["parentId"] != parent
                or row["branch"] != branch or row["firstTriangle"] * 3 != len(groups[parent])
                or row["triangleCount"] != 4 or len(points) != 12):
            raise ValueError("Wrong occurrence range or parent")
        groups[parent].extend(points)
    return groups


def distinct_points(raw, expected):
    # The existing Pair probe checks sorted distinct root vertices. Reconstruct
    # their keys without applying the local axis matrix a second time.
    data = bytearray(raw)
    _, _, offset = split_pose(raw)
    struct.pack_into("<16d", data, offset, *IDENTITY)
    by_vertex = {}
    for vertex, point in zip(saved_points(data, []), expected, strict=True):
        check_point(point, by_vertex.setdefault(vertex, point), "shared vertex")
    return [by_vertex[vertex] for vertex in sorted(by_vertex)]


def verify(server, version, root):
    inputs, occurrences, previews = prepare(server, version, root)
    groups = {case: preview_groups(occurrences, previews[case]) for case in CASES}
    expected = {case: {p: distinct_points(raw, points[p]) for p, raw in inputs.items()}
                for case, points in groups.items()}
    check_inputs(root, inputs)
    run_core(version, root, image_stages=True)
    check_inputs(root, inputs)
    # Includes XML hierarchy, file set, pose controls for B and sockets 7 and 11,
    # identity checks and byte equality outside the single matrix record.
    count, changed, matrix_error, _ = check_outputs(version, root, inputs, expected, reverse=False)
    if count != 12 * len(CASES):
        raise ValueError("Missing distinct vertices")

    output = root / "schemes"
    poses = json.loads((output / "poses.json").read_text(encoding="utf-8-sig"))
    final_hashes, fixed = {}, None
    worst = 0
    for case, pose in zip(CASES, poses, strict=True):
        checked = 0
        for parent, wanted in groups[case].items():
            saved = (Path(pose["File"]).parent / "Images" / f"{parent}.osd").read_bytes()
            sha = digest(saved)
            if final_hashes.setdefault(parent, sha) != sha:
                raise ValueError("Image bytes changed with angle")
            local = saved_points(saved, [])
            if parent == "AxisX1":
                if fixed is not None and local != fixed:
                    raise ValueError("Fixed part moved")
                fixed = local
            matrix = IDENTITY if parent == "AxisX1" else pose["AxisB"]
            for point, expected_point in zip(local, wanted, strict=True):
                actual = transform_point(matrix, point)
                check_point(actual, expected_point, f"{case} {parent} in X1")
                worst = max(worst, *(abs(a-b) for a, b in zip(actual, expected_point, strict=True)))
                checked += len(actual)
        if checked != 108:
            raise ValueError("Expected 108 ordered X1 coordinates per case")
        check_stages(pose, PINS, final_hashes)
    print(version, len(CASES), "Swiss drafts, 108 coordinates each, max X1 error", worst,
          "mm, changed OSD count", changed, "max matrix delta", matrix_error)
    for parent, sha in final_hashes.items():
        print(parent, "input", PINS[parent], "saved", sha)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=VERSIONS)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-facets-") as directory:
        verify(args.server.resolve(strict=True), args.version, Path(directory).resolve())
