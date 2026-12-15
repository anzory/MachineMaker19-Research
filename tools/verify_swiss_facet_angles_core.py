"""Verify pair-distinct facet placement after Swiss MachineCore angle round-trips."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from swiss_facet_inputs import PINS, prepare
from verify_base_points import saved_points
from verify_milling_worker import split_pose
from verify_step_facet_package_mcp import digest
from verify_step_import_mcp import VERSIONS
from verify_swiss_angle_precision import CASES, frame_error, single
from verify_swiss_facet_core import check_inputs, preview_groups
from verify_swiss_facet_draft_mcp import SAVED_PINS
from verify_swiss_manual_b_mcp import FIXTURES, IDENTITY, check_matrix
from verify_swiss_pair_core import check_schema, run_core
from verify_swiss_placements_mcp import check_point, transform_point


def check_pose(pose, requested, serialized, loaded, output, seen):
    if tuple(pose["Requested"]) != requested:
        raise ValueError(f"{requested}: unexpected probe request {pose['Requested']}")
    if (pose["AngleTypes"] != ["System.Single"] * 2
            or tuple(pose["Assigned"]) != tuple(map(single, requested))
            or (pose["Initial"], pose["Design"]) != loaded):
        raise ValueError(f"{requested}: unexpected Single assignment or reloaded angles")
    if (pose["Parent"] != "X1" or pose["Template"] != "Type A (X2 - Y)"
            or pose["X1TurnNumbers"] != [7] or pose["BTools1Numbers"] != [11]
            or pose["BTools2Numbers"] or pose["Thickness"] != 10
            or (pose["Group"], Path(pose["Image"]).name, pose["ParameterName"], pose["Address"])
            != ("LatheMilling", "None.bmp", "AxisBPos", "B")):
        raise ValueError(f"{requested}: unexpected parent, tool blocks or template fields")

    path = Path(pose["File"])
    if path.parent.parent != output or path.resolve(strict=True) != path:
        raise ValueError(f"{requested}: unexpected XML path {path}")
    check_schema(path, *serialized, seen)
    machine, = ET.parse(path).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    axis = machine.find("MachineStateParameters/AxisBPos")
    design = axis.find("DesignTimeValue")
    xml_angles = (float(axis.find("InitialValue").attrib["DefaultValue"]),
                  float(design.attrib["DefaultValue"]) if design is not None else 0)
    if xml_angles != serialized:
        raise ValueError(f"{requested}: expected XML angles {serialized}, got {xml_angles}")
    if any(field is not None for field in (axis.find("Address"), machine.find("Group"), machine.find("Image"))):
        raise ValueError(f"{requested}: inherited fields were written explicitly")
    return path


def check_images(path, pose, inputs, expected, fixed):
    coordinates = 0
    max_error = 0
    for parent, original in inputs.items():
        image = path.parent / "Images" / f"{parent}.osd"
        if image.resolve(strict=True) != image or not image.is_file():
            raise ValueError(f"{path}: expected a regular OSD for {parent}")
        saved = image.read_bytes()
        if digest(saved) != SAVED_PINS[parent]:
            raise ValueError(f"{path}: unexpected saved SHA-256 for {parent}")
        if parent == "AxisB":
            # In this pinned fixture the writer changes only two negative zeros to positive zeros.
            changes = [(i, a, b) for i, (a, b) in enumerate(zip(original, saved, strict=True)) if a != b]
            if changes != [(113, 128, 0), (145, 128, 0)]:
                raise ValueError(f"{path}: unexpected AxisB byte changes {changes}")
        body, matrix, start = split_pose(original)
        saved_body, saved_matrix, offset = split_pose(saved)
        if start is None or offset != start or saved_body != body:
            raise ValueError(f"{path}: OSD records outside Matrix changed for {parent}")
        check_matrix(saved_matrix, matrix, f"{path} {parent} OSD Matrix")

        local = saved_points(saved, [])
        if parent == "AxisX1":
            if fixed is not None and local != fixed:
                raise ValueError(f"{path}: fixed part moved")
            fixed = local
        to_x1 = IDENTITY if parent == "AxisX1" else pose["AxisB"]
        for index, (point, wanted) in enumerate(zip(local, expected[parent], strict=True)):
            actual = transform_point(to_x1, point)
            check_point(actual, wanted, f"{path} {parent} X1 vertex {index}")
            max_error = max(max_error, *(abs(a - b) for a, b in zip(actual, wanted, strict=True)))
            coordinates += len(actual)
    if coordinates != 108:
        raise ValueError(f"{path}: expected 108 ordered X1 coordinates, got {coordinates}")
    return fixed, max_error


def verify(server, version, root):
    # Preview the known reloaded angles, including cases rounded in XML or Single.
    loaded_cases = {case: tuple(map(single, xml)) for case, xml in CASES.items()}
    preview_cases = tuple(dict.fromkeys(loaded_cases.values()))
    inputs, occurrences, previews = prepare(server, version, root, cases=preview_cases)
    groups = {case: preview_groups(occurrences, previews[case]) for case in preview_cases}
    check_inputs(root, inputs)
    run_core(version, root, angle_precision=True)
    check_inputs(root, inputs)

    output = root / "schemes"
    poses = json.loads((output / "poses.json").read_text(encoding="utf-8-sig"))
    controls = json.loads((FIXTURES / f"v{version}" / "poses.json").read_text(encoding="utf-8-sig"))
    zero, = [row for row in controls if row["Initial"] == row["Design"] == 0]
    seen = set()
    fixed = None
    max_frame = max_x1 = 0
    for (requested, serialized), pose in zip(CASES.items(), poses, strict=True):
        loaded = loaded_cases[requested]
        path = check_pose(pose, requested, serialized, loaded, output, seen)
        error = frame_error(pose, zero, loaded)
        if error > 1e-8:
            raise ValueError(f"{path}: AxisB or socket matrix error {error}")
        max_frame = max(max_frame, error)
        fixed, error = check_images(path, pose, inputs, groups[loaded], fixed)
        max_x1 = max(max_x1, error)

    print(version, len(seen), "Swiss angle cases, 108 X1 coordinates each, max X1 error", max_x1,
          "mm, max reloaded frame error", max_frame)
    for parent, pin in PINS.items():
        print(parent, "input", pin, "saved", SAVED_PINS[parent])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=VERSIONS)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-facet-angles-") as directory:
        verify(args.server.resolve(strict=True), args.version, Path(directory).resolve())
