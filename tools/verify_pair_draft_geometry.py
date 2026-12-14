"""Verify the synthetic STEP Pair in the static Base frame of a saved milling draft."""

from itertools import combinations
from math import dist, isfinite
from pathlib import Path
import struct
import xml.etree.ElementTree as ET

from step_pair import POINTS
from verify_milling_worker import IDENTITY, check_template, split_pose
from verify_reference_layout import transform as apply_pose
from verify_reference_points import ZERO, add, pose, sub, translation
from verify_step_pair import primitives, transform as step_placement
from verify_step_units import SCALES


def pair_geometry(xml: Path, unit: str, sample: dict) -> int:
    """Return the number of checked surface and line coordinate components."""
    scale = SCALES[unit]
    ref = sample["referencePoints"]
    face, table = ref["spindleFace"], ref["tableCenter"]
    delta = sub(table, face)
    if delta != tuple(sample["workpieceBase"]):
        raise ValueError("Reference sample has inconsistent AxisY coordinates")

    machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    check_template(machine, ("X", "Z"))
    schema, = machine.findall("Schema")
    y, = schema.findall("SCType[@ID='AxisY']")
    x, = y.findall("SCType[@ID='AxisX']")
    z, = schema.findall("SCType[@ID='AxisZ']")
    tool, = z.findall("SCType[@ID='Tool']")
    wrapper, = x.findall("SCType[@ID='WorkpieceWorkpieceWrapper']")
    workpiece, = wrapper.findall("SCType[@ID='Workpiece']")
    if (translation(y) != delta
            or any(translation(node) != ZERO for node in (schema, x, z, tool, wrapper, workpiece))):
        raise ValueError("Unexpected Base, axis or holder offset")

    components = 0
    for index, (axis, node, parent_offset, origin) in enumerate((
            ("X", x, translation(y), table), ("Z", z, ZERO, face))):
        image, = node.findall("ImageFile")
        path = image.attrib["DefaultValue"].replace("\\", "/")
        body, matrix, _ = split_pose((xml.parent / path).read_bytes())
        if matrix != pose(sub(ZERO, origin)):
            raise ValueError(f"Unexpected Matrix for {path}")

        # The primitive reader expects an explicit identity. Decode the vertex payload
        # in memory, then place the decoded vertices using the actual saved Matrix.
        surface, lines, _ = primitives(body + b"\x07" + struct.pack("<16d", *IDENTITY))
        offset = add(parent_offset, translation(node))
        base_surface = [add(apply_pose(matrix, point), offset) for point in surface]
        base_lines = [add(apply_pose(matrix, point), offset) for point in lines]
        vertices = base_surface + base_lines
        if not base_surface or not all(isfinite(c) for point in vertices for c in point):
            raise ValueError(f"Missing surface or nonfinite vertex in {path}")

        corners = [sub(tuple(scale * c for c in step_placement(point, index)), face)
                   for point in POINTS]
        midpoints = {tuple((a + b) / 2 for a, b in zip(start, end, strict=True))
                     for start, end in combinations(corners, 2)}
        permitted = midpoints.union(corners)
        tolerance = 1e-5 * scale
        measured = [min(base_surface, key=lambda point: dist(point, corner)) for corner in corners]
        if any(dist(actual, expected) > tolerance for actual, expected in zip(measured, corners, strict=True)):
            raise ValueError(f"Missing STEP corner in Base for axis {axis}")
        if any(min(dist(point, expected) for expected in permitted) > tolerance for point in vertices):
            raise ValueError(f"Unexpected surface or line vertex in Base for axis {axis}")
        for i, j in combinations(range(len(POINTS)), 2):
            if abs(dist(measured[i], measured[j]) - scale * dist(POINTS[i], POINTS[j])) > tolerance:
                raise ValueError(f"Unexpected STEP edge length in Base for axis {axis}")
        components += 3 * len(vertices)
    return components
