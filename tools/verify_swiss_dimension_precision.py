"""Compare Swiss Pair dimension inputs, native properties, XML and reloaded frames."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from swiss_pair_images import prepare
from verify_swiss_manual_b_mcp import FIXTURES, multiply, rotate_about_center
from verify_swiss_pair_core import run_core


# The last row probes the writer only. A draft still requires positive thickness.
CASES = {
    (45.25, 12.5): ((-4.5, 6.25, -8.75, 23.75), None),
    (0, 90): ((0, 0, 0, 10), None),
    (30, 0): ((-0.1, 0.2, 0.3, 0.1), None),
    (45, 0): ((0.0009765625, -0.0009765625, 0.001953125, 0.0009765625), (0, 0, 0.001953125, 0)),
    (12.5, 73.75): ((89.9990234375, -89.9990234375, 30.12345, 89.9990234375),
                    (89.99902, -89.99902, 30.12345, 89.99902)),
    (0, 0): ((0.001, -0.001, 0.000999, 0.001), (0.001, -0.001, 0, 0.001)),
    (90, 0): ((123.456789, -2.123456789, 17.625, 10.123456789), (123.45679, -2.1234567, 17.625, 10.123457)),
    (90, 90): ((-123.456, 987.654, 12.345, 23.456), None),
    (45, 45): ((1.25, 2.5, -3.75, 0), None),
}


def frame_error(pose, zero, center):
    rotation = rotate_about_center(pose["Initial"] - pose["Design"], center)
    maximum = 0
    for key in ("AxisB", "Lathe7", "Axial11"):
        expected = list(zero[key])
        if key != "Lathe7":
            # Move the zero-angle frame and its main socket together before rotating.
            for index, value in zip((3, 7, 11), center, strict=True):
                expected[index] = value + (expected[index] - zero["AxisB"][index])
            expected = multiply(rotation, expected)
        for actual, wanted in zip(pose[key], expected, strict=True):
            delta = abs(actual - wanted)
            if not delta < float("inf"):
                raise ValueError(f"{key}: nonfinite coordinate")
            maximum = max(maximum, delta)
    return maximum


def verify(server, version, root):
    prepare(server, version, root)
    run_core(version, root, dimension_precision=True)
    rows = json.loads((root / "schemes/poses.json").read_text(encoding="utf-8-sig"))
    controls = json.loads((FIXTURES / f"v{version}/poses.json").read_text(encoding="utf-8-sig"))
    zero, = [c for c in controls if c["Initial"] == c["Design"] == 0]
    pending = dict(CASES)
    maximum = 0
    for row in rows:
        angles = row["Initial"], row["Design"]
        requested, shortened = pending.pop(angles)
        if (row["DimensionTypes"] != ["System.Double"] * 4 or tuple(row["Requested"]) != requested
                or tuple(row["Assigned"]) != requested):
            raise ValueError(f"Unexpected dimension storage for {angles}")
        path = Path(row["File"]).resolve(strict=True)
        if not path.is_relative_to(root / "schemes"):
            raise ValueError("Unexpected XML path")
        dims, = ET.parse(path).findall("./SCType[@Type='SwissLathe2ChannelTemplate']/MachineDimensions")
        xml = tuple(float(dims.find(key).attrib["DefaultValue"]) for key in
                    ("BAxis/CenterX", "BAxis/CenterY", "BAxis/CenterZ", "AxialTools/Thickness"))
        if xml != (shortened or requested) or tuple(row["Loaded"]) != xml:
            raise ValueError(f"Unexpected dimensions for {angles}: {requested} -> {xml} -> {row['Loaded']}")
        maximum = max(maximum, frame_error(row, zero, xml[:3]))
        print(version, angles, requested, xml, frame_error(row, zero, requested[:3]))
    if pending or maximum > 1e-8:
        raise ValueError(f"Missing cases or matrix error: {pending}, {maximum}")
    print(version, len(rows), "dimension cases, max reloaded frame error", maximum)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=["19", "20"])
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-dimension-precision-") as temp:
        verify(args.server.resolve(strict=True), args.version, Path(temp).resolve())
