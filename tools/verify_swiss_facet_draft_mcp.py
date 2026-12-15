"""Verify pinned synthetic Swiss facet drafts and their saved OSDs over MCP."""

import argparse
from itertools import product
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from swiss_facet_inputs import DEFAULT_BRANCHES, DIMENSIONS, MANIFEST_SHA, PINS, POSES, SOURCE, SPLITS, prepare
from swiss_pair_images import CASES as SAVED_CASES
from swiss_holder_reference import CONTROL_POSITION, POSITIONS, expected_xml, holder_frames, xml_points
from verify_base_points import saved_points
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_facet_package_mcp import MANIFEST, call, digest, expected_package
from verify_step_geometry_mcp import inventory, unchanged
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_swiss_draft_mcp import HOLDER_READBACK, PARENTS, check_xml
from verify_swiss_facet_core import check_inputs, preview_groups
from verify_swiss_facet_mcp import FRAME, fixtures
from verify_swiss_grouped_mcp import EDITOR_VERSIONS
from verify_swiss_local_reference import reference
from verify_swiss_manual_b_mcp import CENTER, IDENTITY, check_matrix, multiply, preview, rotate_about_center, setup
from verify_swiss_placements_mcp import check_point, transform_point


TOOL = "create_swiss_facet_draft"
PROFILE = "SWISS_DRAFT_PROFILE"
CASES = SAVED_CASES + (
    (0, 90), (90, 45), (12.5, 73.75), (45.25, 12.5), (0.0625, 0), (89.9375, 89.9375),
)
LOSSY_ANGLES = (0.1, 0.0009765625, 89.9990234375)
SAVED_PINS = {
    "AxisX1": "4d9e6fcd445441e2164bd8aa1ece428f195ca894b6a9482e569225ff91c6fb99",
    "AxisB": "59c1c591309373e539a2670fe82947147e78a991cec549fcfe661fa2c9a7e039",
}


def check_draft(send, root, scratch, request, inputs, occurrences, points, parents, version, seen,
                pins, saved_pins):
    files_before, paths_before = inventory(root)
    result = call(send, TOOL, request)
    images, listed = result.pop("images"), result.pop("inventory")
    compare(occurrences, result.pop("occurrences"))
    directory = Path(result["directory"])
    if (scratch not in directory.parents or directory.resolve(strict=True) != directory
            or not directory.is_dir() or directory.relative_to(root) in paths_before):
        raise ValueError(f"Unexpected Swiss facet draft directory: {directory}")
    xml = Path(result["xmlPath"])
    if xml.parent != directory or xml.suffix != ".xml" or not xml.is_file():
        raise ValueError(f"Unexpected Swiss facet draft XML path: {xml}")

    editor_version, guid = EDITOR_VERSIONS[version], result["guid"]
    compare(dict(schema="mm.swiss-facet-draft/1", template="Type A (X2 - Y)", units="mm",
                 sourceSha256=SOURCE, manifestSha256=MANIFEST_SHA, directory=str(directory),
                 temporary=True, id=xml.stem, guid=guid, xmlPath=str(xml), editorVersion=editor_version,
                 editorVersionStatus="written", restoredBlockEnabled=dict(x1Turn=False, bTools1=False),
                 holderReadback=HOLDER_READBACK,
                 editorVerified=False, camVerified=False, motionChecked=False, chChecked=False), result)
    value = request["setup"]
    effective, center = check_xml(xml, value, editor_version, guid, seen)
    positions = value.get("holderPositionsMm", dict(lathe7=CONTROL_POSITION, axial11=CONTROL_POSITION))
    if xml_points(xml) != expected_xml(positions["lathe7"], positions["axial11"]):
        raise ValueError(f"{xml}: wrong holder positions")
    neutral_parent = list(parents[0, 0])
    neutral_parent[3:12:4] = center
    axis_b = multiply(rotate_about_center(effective, center), neutral_parent)
    angles = value["initialDeg"], value["designDeg"]
    if center == CENTER and angles in parents:
        check_matrix(axis_b, parents[angles], f"{xml} AxisB in X1")

    files = {xml.name: xml.read_bytes()}
    if not isinstance(images, list):
        raise ValueError("Expected a list of Swiss facet images")
    checked = 0
    for (branch, parent), row in zip(PARENTS.items(), images, strict=True):
        name = f"Images/{parent}.osd"
        image = directory / name
        if image.resolve(strict=True) != image or not image.is_file():
            raise ValueError(f"Expected a regular OSD: {image}")
        raw = files[name] = image.read_bytes()
        if digest(raw) != saved_pins[parent]:
            raise ValueError(f"Unexpected saved SHA-256 for {parent}")
        input_body, input_matrix, input_offset = split_pose(inputs[parent])
        body, matrix, offset = split_pose(raw)
        if input_offset is None or offset != input_offset or body != input_body:
            raise ValueError(f"{parent}: OSD records outside Matrix changed")
        check_matrix(matrix, input_matrix, f"{parent} saved matrix")
        metadata = dict(row)
        check_matrix(metadata.pop("localMatrixRowMajor"), input_matrix, f"{parent} reported matrix")
        compare(dict(branch=branch, parentId=parent, model=name, sourceOsdSha256=pins[parent],
                     sha256=saved_pins[parent], triangleCount=len(points[parent]) // 3), metadata)
        to_x1 = IDENTITY if branch == "fixed" else axis_b
        for index, (saved, wanted) in enumerate(zip(saved_points(raw, []), points[parent], strict=True)):
            actual = transform_point(to_x1, saved)
            check_point(actual, wanted, f"{angles} {parent} X1 vertex {index}")
            checked += len(actual)
    if checked != 108:
        raise ValueError(f"{angles}: expected 108 ordered X1 coordinates, checked {checked}")

    items = [dict(path=name, size=len(files[name]), sha256=digest(files[name])) for name in sorted(files)]
    compare(dict(schema="mm.swiss-files/1", files=items), listed)
    paths = {directory / name for name in files}
    new_paths = paths | {parent for path in paths for parent in path.parents if scratch in parent.parents}
    new_files = {(directory / row["path"]).relative_to(root).as_posix(): row["sha256"] for row in items}
    expected = files_before | new_files, paths_before | {path.relative_to(root) for path in new_paths}
    unchanged(root, expected)
    return expected


def check_rejections(send, root, source, request):
    before = inventory(root)
    for holders in (None, {}, dict(lathe7=[1, 2, 3]), dict(lathe7=[1, 2], axial11=[1, 2, 3])):
        call(send, TOOL, dict(request, setup=dict(request["setup"], holderPositionsMm=holders)), PROFILE)
        unchanged(root, before)
    for index in range(6):
        points = [list(row) for row in POSITIONS[0]]
        points[index // 3][index % 3] = 89.9990234375
        value = dict(request["setup"], holderPositionsMm=dict(lathe7=points[0], axial11=points[1]))
        call(send, TOOL, dict(request, setup=value), "SWISS_HOLDER_PRECISION")
        unchanged(root, before)
    bindings = request["bindings"]
    first, second, third = bindings
    pose = request["assemblyToX1"]
    matrix = pose["matrixRowMajor"]
    scaled = list(matrix)
    scaled[:3] = [2 * value for value in matrix[:3]]
    reflected = list(matrix)
    reflected[:3] = [-value for value in matrix[:3]]
    projective = list(matrix)
    projective[12] = 1
    remote = list(matrix)
    remote[3] = 1e30
    for changes, error in (
        (dict(manifestSha256="0" * 64), "STEP_MANIFEST_MISMATCH"),
        (dict(setup=setup(0, 0, thickness=0)), PROFILE),
        (dict(setup=setup(0, 0, thickness=-1)), PROFILE),
        (dict(assemblyToX1=dict(pose, matrixRowMajor=scaled)), PROFILE),
        (dict(assemblyToX1=dict(pose, matrixRowMajor=reflected)), PROFILE),
        (dict(assemblyToX1=dict(pose, matrixRowMajor=projective)), PROFILE),
        (dict(assemblyToX1=dict(pose, matrixRowMajor=remote)), "SWISS_DIMENSION_PRECISION"),
        (dict(assemblyToX1=dict(pose, frame="assembly")), PROFILE),
        (dict(assemblyToX1=dict(pose, units="inch")), PROFILE),
        (dict(bindings=[dict(row, branch="fixed") for row in bindings]), PROFILE),
        (dict(bindings=[dict(row, branch="rotating") for row in bindings]), PROFILE),
        (dict(bindings=[first, second]), PROFILE),
        (dict(bindings=[first, second, dict(third, nodeId=second["nodeId"])]), PROFILE),
        (dict(bindings=[first, second, dict(third, nodeId="unrecognized-part")]), PROFILE),
        (dict(bindings=[first, second, dict(third, branch="unsupported")]), PROFILE),
    ):
        call(send, TOOL, dict(request, **changes), error)
        unchanged(root, before)

    for rejected, error in ((LOSSY_ANGLES, "SWISS_ANGLE_PRECISION"), ((-1, 91), PROFILE)):
        for angle in rejected:
            for value in (setup(angle, 0), setup(0, angle)):
                call(send, TOOL, dict(request, setup=value), error)
                unchanged(root, before)

    lossy = 0.0009765625
    for axis in range(3):
        center = CENTER.copy()
        center[axis] = lossy
        call(send, TOOL, dict(request, setup=setup(0, 0, center=center)), "SWISS_DIMENSION_PRECISION")
        unchanged(root, before)
    call(send, TOOL, dict(request, setup=setup(0, 0, thickness=lossy)), "SWISS_DIMENSION_PRECISION")
    unchanged(root, before)
    call(send, TOOL, dict(request, setup=setup(0, 0, center=[1e30, 0, 0])), "SWISS_DIMENSION_PRECISION")
    unchanged(root, before)

    fixture, = [entry for entry in fixtures("mm", 1) if entry[0] == "pair-distinct"]
    _, raw, definition, occurrence_ids, parts = fixture
    changed = raw + b"\n"
    changed_sha = digest(changed)
    files, _, _ = expected_package(changed_sha, definition, occurrence_ids, parts)
    source.write_bytes(changed)
    try:
        changed_inventory = inventory(root)
        call(send, TOOL, request, "STEP_DIGEST_MISMATCH")
        unchanged(root, changed_inventory)
        call(send, TOOL, dict(request, sourceSha256=changed_sha,
                              manifestSha256=digest(files[MANIFEST])), PROFILE)
        unchanged(root, changed_inventory)
    finally:
        source.write_bytes(raw)
    unchanged(root, before)


def verify_profile(server, version, root, parents, seen, *, center=CENTER, thickness=10, cases=CASES,
                   frame=FRAME, branches=DEFAULT_BRANCHES, pins=PINS, saved_pins=SAVED_PINS,
                   rejections=False, reverse_bindings=False, holders=None):
    root.mkdir()
    inputs, occurrences, previews = prepare(
        server, version, root, cases=cases, center=center, thickness=thickness, frame=frame,
        branches=branches, pins=pins)
    check_inputs(root, inputs, pins)
    work, scratch = root / "STEP inputs", root / "server temp"
    source = work / "pair-distinct.step"
    if digest(source.read_bytes()) != SOURCE:
        raise ValueError("Unexpected pair-distinct source SHA-256")
    bindings = [dict(nodeId=row["nodeId"], branch=row["branch"]) for row in occurrences]
    request = dict(path=str(source), sourceSha256=SOURCE, manifestSha256=MANIFEST_SHA,
                   setup=setup(0, 0, center=center, thickness=thickness), assemblyToX1=frame,
                   bindings=bindings)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    cam = Path(os.environ["ProgramFiles"]) / f"Sprut Technology/SprutCAM {version}/Bin64/sc.exe"
    expected = inventory(root)
    with patch.dict(os.environ, MM_CAM_EXE=str(cam)), stdio_session(server, installation, work, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == TOOL]
        schema = tool["inputSchema"]
        if (tool.get("annotations", {}).get("readOnlyHint") is not False
                or set(schema["required"]) != set(request) or set(schema["properties"]) != set(request)):
            raise ValueError(f"Unexpected {TOOL} schema or annotations")
        unchanged(root, expected)
        requests = [(angles, bindings) for angles in cases]
        if rejections:
            check_rejections(send, root, source, request)
        if reverse_bindings:
            requests.append((cases[0], bindings[::-1]))
        for angles, ordered_bindings in requests:
            args = dict(request, setup=setup(*angles, center=center, thickness=thickness),
                        bindings=ordered_bindings)
            if holders is not None:
                args["setup"]["holderPositionsMm"] = dict(lathe7=holders[0], axial11=holders[1])
                actual = preview(send, args["setup"], "custom holder preview")
                for key, matrix in holder_frames(version, *angles, center, thickness, *holders).items():
                    check_matrix(actual[key], matrix, key)
                unchanged(root, expected)
            points = preview_groups(occurrences, previews[angles], branches)
            expected = check_draft(send, root, scratch, args, inputs, occurrences, points,
                                   parents, version, seen, pins, saved_pins)
    unchanged(root, expected)
    check_inputs(root, inputs, pins)


def verify(server, version, root):
    parents, _ = reference(version)
    seen = set()
    verify_profile(server, version, root / "standard", parents, seen, rejections=True, reverse_bindings=True)
    for index, (center, thickness, angles, input_sha, saved_sha) in enumerate(DIMENSIONS, start=1):
        verify_profile(server, version, root / f"dimensions {index}", parents, seen,
                       center=center, thickness=thickness, cases=(angles,),
                       pins=dict(PINS, AxisB=input_sha), saved_pins=dict(SAVED_PINS, AxisB=saved_sha))
        holders = (POSITIONS[0], POSITIONS[0], POSITIONS[1],
                   (POSITIONS[2][0], (89.99902, 0.1, -89.99902)))[index - 1]
        verify_profile(server, version, root / f"holders {index}", parents, seen,
                       center=center, thickness=thickness, cases=(angles,), holders=holders,
                       pins=dict(PINS, AxisB=input_sha), saved_pins=dict(SAVED_PINS, AxisB=saved_sha))
    center, thickness, angles = DIMENSIONS[0][:3]
    split_branches = {branches for branches in product(PARENTS, repeat=3) if len(set(branches)) == 2}
    for branches in sorted(split_branches - {DEFAULT_BRANCHES}):
        pins, saved_pins = SPLITS[branches]
        verify_profile(server, version, root / "-".join(branches), parents, seen,
                       center=center, thickness=thickness, cases=(angles,), branches=branches,
                       pins=pins, saved_pins=saved_pins, reverse_bindings=True)
    for name, frame, branches, pins, saved_pins in POSES:
        directory = root / f"pose {name} {'-'.join(branches)}"
        verify_profile(server, version, directory, parents, seen, center=center, thickness=thickness,
                       cases=(angles,), frame=frame, branches=branches, pins=pins, saved_pins=saved_pins)
    print(version, len(seen), "Swiss facet drafts, 108 X1 coordinates each, preserved after EOF")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=VERSIONS)
    options = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-facet-draft-") as directory:
        verify(options.server.resolve(strict=True), options.version, Path(directory).resolve())
