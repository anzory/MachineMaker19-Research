"""Reconstruct X1 holder frames from the measured Swiss zero-angle poses."""
import json
import xml.etree.ElementTree as ET

from verify_swiss_manual_b_mcp import FIXTURES, multiply, rotate_about_center


CONTROL_POSITION = (1, 2, 3)
POSITIONS = (
    ((4.25, -5.5, 6.75), (-7.125, 8.25, -9.5)),
    ((0.1, -0.2, 0.3), (0, 0, 0)),
    ((0.0009765625, -0.0009765625, 0.001953125), (89.9990234375, 0.1, -89.9990234375)),
)


def xml_points(path):
    machine, = ET.parse(path).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    result = []
    for group in ("LatheTools", "AxialTools"):
        holder, = machine.findall(f"MachineDimensions/{group}/Tool1")
        point = []
        for axis in "XYZ":
            field, = holder.findall(axis)
            point.append(float(field.attrib["DefaultValue"].replace(",", ".")))
        result.append(tuple(point))
    return tuple(result)


def expected_xml(lathe, axial):
    x, y, z = lathe
    u, v, w = axial
    return (z, -x, -y), (-v, -u, -w)


def translation(x, y, z):
    return [1, 0, 0, x,
            0, 1, 0, y,
            0, 0, 1, z,
            0, 0, 0, 1]


def holder_delta(position):
    return translation(*(new - old for new, old in zip(position, CONTROL_POSITION, strict=True)))


def holder_frames(version, initial, design, center, thickness, lathe, axial):
    """Return row-major X1 frames for block-local holder positions in mm."""
    if version not in ("19", "20"):
        raise ValueError(f"Unexpected Swiss fixture version: {version!r}")

    path = FIXTURES / f"v{version}" / "poses.json"
    controls = json.loads(path.read_text(encoding="utf-8-sig"))
    zero, = [pose for pose in controls if pose["Initial"] == pose["Design"] == 0]

    # The measured holder bases map the block-local position deltas into X1.
    lathe_frame = multiply(zero["Lathe7"], holder_delta(lathe))
    axial_frame = multiply(zero["Axial11"], holder_delta(axial))

    # Shift the rotating assembly from the measured center to the requested center.
    center_delta = translation(*(new - old for new, old in
                                 zip(center, zero["AxisB"][3:12:4], strict=True)))
    axial_frame = multiply(center_delta, axial_frame)
    axial_frame = multiply(rotate_about_center(initial - design, center), axial_frame)

    # MM-08 defines the counter frame relative to the main axial holder.
    counter_relative = [0, 1, 0, 0,
                        1, 0, 0, 0,
                        0, 0, -1, thickness,
                        0, 0, 0, 1]
    return {
        "lathe7": lathe_frame,
        "axial11": axial_frame,
        "predictedCounter11": multiply(axial_frame, counter_relative),
    }
