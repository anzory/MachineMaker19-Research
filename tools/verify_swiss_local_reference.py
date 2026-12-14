"""Verify the AxisB-local STEP placement against the saved Swiss MM-05 poses."""
import json
import math
import xml.etree.ElementTree as ET

from verify_swiss_manual_b_mcp import (
    CENTER, FIXTURES, IDENTITY, check_matrix, check_number, multiply, rotate_about_center,
)
from verify_swiss_step_mcp import ASSEMBLY_TO_X1


SAVED_ANGLES = {(0, 0), (45, 0), (90, 0), (45, 45), (90, 90)}
SAMPLE_POINTS = ((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1))


def fixture_setup(path, initial, design, expected_center=CENTER):
    machine = ET.parse(path).find("./SCType[@Type='SwissLathe2ChannelTemplate']")
    if machine is None or machine.find("Schema/AxisY1/AxisX1/AxisB") is None:
        raise ValueError(f"{path}: expected AxisY1/AxisX1/AxisB in the Swiss template")
    axis = machine.find("MachineStateParameters/AxisBPos")
    control = None if axis is None else axis.find("AxisControl")
    if control is None or control.get("DefaultValue") != "Manual":
        raise ValueError(f"{path}: expected manual AxisB control")

    xml_initial = float(axis.find("InitialValue").attrib["DefaultValue"])
    design_element = axis.find("DesignTimeValue")
    xml_design = float(design_element.attrib["DefaultValue"]) if design_element is not None else 0
    check_number(xml_initial, initial, f"{path} InitialValue")
    check_number(xml_design, design, f"{path} DesignTimeValue")
    dimensions = machine.find("MachineDimensions/BAxis")
    center = [float(dimensions.find(f"Center{axis}").attrib["DefaultValue"]) for axis in "XYZ"]
    for axis_name, actual, expected in zip("XYZ", center, expected_center, strict=True):
        if actual != expected:
            raise ValueError(f"{path}: Center{axis_name} expected {expected}, received {actual}")
    return xml_initial - xml_design, center


def inverse_pose(matrix, label):
    rotation_rows = [[matrix[col * 4 + row] for col in range(3)] for row in range(3)]
    translation = matrix[3:12:4]
    inverse = []
    for row in rotation_rows:
        inverse.extend([*row, -sum(value * offset for value, offset in zip(row, translation, strict=True))])
    inverse.extend([0, 0, 0, 1])
    check_matrix(multiply(inverse, matrix), IDENTITY, f"{label} rigid inverse")
    return inverse


def verify_points(reconstruction, angle, center, label):
    theta = math.radians(angle)
    cosine, sine = math.cos(theta), math.sin(theta)
    _, center_y, center_z = center
    for point in SAMPLE_POINTS:
        u, v, w = point
        x, y, z = 8.5 - v, -17.25 + u, 32.75 + w
        dy, dz = y - center_y, z - center_z
        expected = (x, center_y + cosine * dy - sine * dz, center_z + sine * dy + cosine * dz)
        for index, (axis, coordinate) in enumerate(zip("XYZ", expected, strict=True)):
            row = reconstruction[index * 4:index * 4 + 4]
            actual = sum(value * component for value, component in zip(row, (*point, 1), strict=True))
            check_number(actual, coordinate, f"{label} reconstructed point {point}.{axis}")


def reference(version):
    """Return saved AxisB-to-X1 matrices and the constant assembly-to-AxisB matrix."""
    if version not in ("19", "20"):
        raise ValueError(f"Unexpected Swiss fixture version: {version!r}")
    folder = FIXTURES / f"v{version}"
    poses = json.loads((folder / "poses.json").read_text(encoding="utf-8-sig"))
    parents = {(pose["Initial"], pose["Design"]): pose["AxisB"] for pose in poses}
    if len(poses) != len(SAVED_ANGLES) or parents.keys() != SAVED_ANGLES:
        raise ValueError(f"{folder}: expected all five saved Swiss poses")
    local = multiply(inverse_pose(parents[0, 0], str(folder / "Swiss_I0_D0.xml")), ASSEMBLY_TO_X1)

    for pose in poses:
        initial, design = pose["Initial"], pose["Design"]
        filename = f"Swiss_I{initial:g}_D{design:g}.xml"
        if pose["File"] != filename or pose["Parent"] != "X1" or pose["Template"] != "Type A (X2 - Y)":
            raise ValueError(f"{folder / filename}: unexpected fixture metadata")
        path = folder / filename
        angle, center = fixture_setup(path, initial, design)
        parent = parents[initial, design]
        rotating = multiply(rotate_about_center(angle, center), ASSEMBLY_TO_X1)
        check_matrix(multiply(inverse_pose(parent, str(path)), rotating), local, f"{path} AxisB-local matrix")
        verify_points(multiply(parent, local), angle, center, str(path))
    return parents, local


if __name__ == "__main__":
    for version in ("19", "20"):
        parents, _ = reference(version)
        print(f"v{version}: AxisB-local placement and X1 reconstruction verified for {len(parents)} poses")
