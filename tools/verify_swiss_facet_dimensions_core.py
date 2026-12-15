"""Verify pair-distinct facet placement after Swiss MachineCore dimension round-trips."""

import argparse
from itertools import product
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from swiss_facet_inputs import DEFAULT_BRANCHES, DIMENSIONS, PINS, POSES, SPLITS, prepare
from verify_base_points import saved_points
from verify_milling_worker import split_pose
from verify_step_facet_package_mcp import digest
from verify_step_import_mcp import VERSIONS
from verify_swiss_dimension_precision import frame_error
from verify_swiss_facet_core import check_inputs, check_stages, preview_groups
from verify_swiss_facet_draft_mcp import SAVED_PINS
from verify_swiss_manual_b_mcp import FIXTURES, IDENTITY, check_matrix
from verify_swiss_pair_core import check_schema, run_core
from verify_swiss_placements_mcp import check_point, transform_point


def check_pose(pose, angles, center, thickness, output, seen):
    path = Path(pose["File"])
    if path.parent.parent != output or path.resolve(strict=True) != path:
        raise ValueError(f"{angles}: unexpected XML path {path}")
    check_schema(path, *angles, seen, center=center)
    if set(output.iterdir()) != {output / "poses.json", path.parent}:
        raise ValueError(f"{output}: expected one saved scheme")

    if ((pose["Initial"], pose["Design"]) != angles or pose["Parent"] != "X1"
            or pose["Template"] != "Type A (X2 - Y)" or pose["X1TurnNumbers"] != [7]
            or pose["BTools1Numbers"] != [11] or pose["BTools2Numbers"]):
        raise ValueError(f"{path}: unexpected angles, parent, template or tool blocks")

    requested = (*center, thickness)
    machine, = ET.parse(path).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    axis = machine.find("MachineStateParameters/AxisBPos")
    design = axis.find("DesignTimeValue")
    xml_angles = (float(axis.find("InitialValue").attrib["DefaultValue"]),
                  float(design.attrib["DefaultValue"]) if design is not None else 0)
    if xml_angles != angles:
        raise ValueError(f"{path}: expected XML angles {angles}, got {xml_angles}")

    dimensions = machine.find("MachineDimensions")
    xml = tuple(float(dimensions.find(key).attrib["DefaultValue"]) for key in
                ("BAxis/CenterX", "BAxis/CenterY", "BAxis/CenterZ", "AxialTools/Thickness"))
    if (pose["DimensionTypes"] != ["System.Double"] * 4
            or tuple(pose["Requested"]) != requested or tuple(pose["Assigned"]) != requested
            or xml != requested or tuple(pose["Loaded"]) != xml or pose["Thickness"] != thickness):
        raise ValueError(f"{path}: unexpected dimensions {pose['Requested']} -> {pose['Assigned']}"
                         f" -> {xml} -> {pose['Loaded']}, expected {requested}")
    return path


def check_images(path, axis_b, inputs, expected, pins, *, check_known_changes=True):
    hashes = {}
    coordinates = 0
    max_error = 0
    for parent, original in inputs.items():
        image = path.parent / "Images" / f"{parent}.osd"
        if image.resolve(strict=True) != image or not image.is_file():
            raise ValueError(f"{path}: expected a regular OSD for {parent}")
        saved = image.read_bytes()
        sha = hashes[parent] = digest(saved)
        if sha != pins[parent]:
            raise ValueError(f"{image}: expected SHA-256 {pins[parent]}, got {sha}")

        if check_known_changes:
            # The original pair-distinct frame yields the same byte changes for every grouping.
            predicted = bytearray(original)
            if parent == "AxisX1":
                for index in (0, 5):
                    struct.pack_into("<d", predicted, 106 + 8 * index, 2 ** -52)
            else:
                predicted[113] = predicted[145] = 0
            if predicted != saved:
                raise ValueError(f"{image}: unexpected MachineCore changes")

        body, matrix, start = split_pose(original)
        saved_body, saved_matrix, offset = split_pose(saved)
        if start is None or start != offset or body != saved_body:
            raise ValueError(f"{image}: OSD records outside Matrix changed")
        check_matrix(saved_matrix, matrix, f"{image} Matrix")

        to_x1 = IDENTITY if parent == "AxisX1" else axis_b
        local = saved_points(saved, [])
        for index, (point, wanted) in enumerate(zip(local, expected[parent], strict=True)):
            actual = transform_point(to_x1, point)
            check_point(actual, wanted, f"{image} X1 vertex {index}")
            max_error = max(max_error, *(abs(a - b) for a, b in zip(actual, wanted, strict=True)))
            coordinates += len(actual)
    if coordinates != 108:
        raise ValueError(f"{path}: expected 108 ordered X1 coordinates, got {coordinates}")
    return hashes, max_error


def verify(server, version, root):
    controls = json.loads((FIXTURES / f"v{version}" / "poses.json").read_text(encoding="utf-8-sig"))
    zero, = [pose for pose in controls if pose["Initial"] == pose["Design"] == 0]
    seen = set()
    max_frame = max_x1 = 0
    expected_splits = {branches for branches in product(("fixed", "rotating"), repeat=3)
                       if len(set(branches)) == 2}
    if set(SPLITS) != expected_splits:
        raise ValueError("Expected all six pair-distinct assignments with both branches populated")

    cases = [(0, *DIMENSIONS[0][:3], branches, pins, saved_pins, None, None)
             for branches, (pins, saved_pins) in SPLITS.items()]
    cases.extend((index, center, thickness, angles, DEFAULT_BRANCHES,
                  dict(PINS, AxisB=input_b_sha), dict(SAVED_PINS, AxisB=saved_b_sha), None, None)
                 for index, (center, thickness, angles, input_b_sha, saved_b_sha)
                 in enumerate(DIMENSIONS[1:], start=1))
    cases.extend((0, *DIMENSIONS[0][:3], branches, pins, saved_pins, name, frame)
                 for name, frame, branches, pins, saved_pins in POSES)
    for case_number, (index, center, thickness, angles, branches, pins, saved_pins, name, frame) in enumerate(cases):
        profile = root / f"profile-{case_number}"
        profile.mkdir()
        frame_options = {"frame": frame} if name is not None else {}
        inputs, occurrences, previews = prepare(
            server, version, profile, cases=(angles,), center=center, thickness=thickness,
            branches=branches, pins=pins, **frame_options,
        )
        expected = preview_groups(occurrences, previews[angles], branches)
        check_inputs(profile, inputs, pins=pins)
        run_core(version, profile, facet_dimensions=index, image_stages=True)
        check_inputs(profile, inputs, pins=pins)

        output = profile / "schemes"
        pose, = json.loads((output / "poses.json").read_text(encoding="utf-8-sig"))
        path = check_pose(pose, angles, center, thickness, output, seen)
        error = frame_error(pose, zero, center)
        if error > 1e-8:
            raise ValueError(f"{path}: AxisB or socket matrix error {error}")
        max_frame = max(max_frame, error)
        hashes, error = check_images(path, pose["AxisB"], inputs, expected, saved_pins,
                                     check_known_changes=name is None)
        check_stages(pose, pins, saved_pins)
        max_x1 = max(max_x1, error)
        for parent, sha in hashes.items():
            print(version, angles, branches, parent, "input", pins[parent], "saved", sha, flush=True)

    print(version, len(seen), "Swiss dimension profiles, 108 X1 coordinates each, max X1 error", max_x1,
          "mm, max reloaded frame error", max_frame)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=VERSIONS)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-facet-dimensions-") as directory:
        verify(args.server.resolve(strict=True), args.version, Path(directory).resolve())
