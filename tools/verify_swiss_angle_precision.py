"""Compare input, Single properties, serialized angles and reloaded Swiss node frames."""
import argparse
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from swiss_pair_images import prepare
from verify_swiss_manual_b_mcp import CENTER, FIXTURES, multiply, rotate_about_center
from verify_swiss_pair_core import run_core


# The decimal text and the Single read from that text are separate observations.
CASES = {
    (45, 0): (45, 0),
    (30, 0): (30, 0),
    (0, 90): (0, 90),
    (90, 45): (90, 45),
    (12.5, 73.75): (12.5, 73.75),
    (0.1, 0): (0.1, 0),
    (30.12345, 0): (30.12345, 0),
    (12.345, 12.345): (12.345, 12.345),
    (0.0009765625, 0): (0, 0),
    (0, 0.0009765625): (0, 0),
    (0.001953125, 0): (0.001953125, 0),
    (89.9990234375, 0): (89.99902, 0),
    (12.25, 89.9990234375): (12.25, 89.99902),
}


def single(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def frame_error(row, reference, angles):
    rotation = rotate_about_center(angles[0] - angles[1], CENTER)
    maximum = 0
    for key in ("AxisB", "Lathe7", "Axial11"):
        expected = reference[key] if key == "Lathe7" else multiply(rotation, reference[key])
        for actual, wanted in zip(row[key], expected, strict=True):
            delta = abs(actual - wanted)
            if not delta < float("inf"):
                raise ValueError(f"{key}: nonfinite coordinate")
            maximum = max(maximum, delta)
    return maximum


def verify(server, version, root):
    prepare(server, version, root, reverse=True)
    run_core(version, root, angle_precision=True)
    poses = json.loads((root / "schemes/poses.json").read_text(encoding="utf-8-sig"))
    controls = json.loads((FIXTURES / f"v{version}" / "poses.json").read_text(encoding="utf-8-sig"))
    zero, = [c for c in controls if c["Initial"] == c["Design"] == 0]
    pending = dict(CASES)
    maximum, exact = 0, 0
    for pose in poses:
        requested = tuple(pose["Requested"])
        assigned = tuple(pose["Assigned"])
        loaded = pose["Initial"], pose["Design"]
        if pose["AngleTypes"] != ["System.Single"] * 2 or assigned != tuple(map(single, requested)):
            raise ValueError(f"Unexpected joint storage for {requested}")
        if (pose["Group"], Path(pose["Image"]).name, pose["ParameterName"], pose["Address"]) != (
                "LatheMilling", "None.bmp", "AxisBPos", "B"):
            raise ValueError(f"Unexpected inherited template fields for {requested}")
        path = Path(pose["File"])
        if not path.resolve(strict=True).is_relative_to(root / "schemes"):
            raise ValueError("Unexpected XML path")
        machine, = ET.parse(path).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
        axis = machine.find("MachineStateParameters/AxisBPos")
        if any(node is not None for node in (axis.find("Address"), machine.find("Group"), machine.find("Image"))):
            raise ValueError("Expected inherited Address, Group and Image")
        x1 = machine.find("Schema/AxisY1/AxisX1")
        if (x1.find("ImageFile").get("DefaultValue") != r"Images\AxisX1.osd"
                or x1.find("AxisB/ImageFile").get("DefaultValue") != r"Images\AxisB.osd"
                or axis.find("AxisControl").get("DefaultValue") != "Manual"
                or machine.find("MachineDimensions/BAxis/Enabled").get("DefaultValue") != "True"):
            raise ValueError("Unexpected Swiss Pair links or axis settings")
        design = axis.find("DesignTimeValue")
        xml = (float(axis.find("InitialValue").attrib["DefaultValue"]),
               float(design.attrib["DefaultValue"]) if design is not None else 0)
        if xml != pending.pop(requested) or loaded != tuple(map(single, xml)):
            raise ValueError(f"Unexpected round-trip {requested} -> {xml} -> {loaded}")
        exact += requested == assigned == xml == loaded
        error = frame_error(pose, zero, loaded)
        maximum = max(maximum, error)
        print(version, requested, assigned, xml, loaded, frame_error(pose, zero, requested), error)
    if pending or maximum > 1e-8 or exact != 6:
        raise ValueError(f"Unexpected cases, matrix error or exact count: {pending}, {maximum}, {exact}")
    print(version, len(poses), "angle cases,", exact, "exact pairs, max reloaded frame error", maximum)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=["19", "20"])
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-angle-precision-") as temp:
        verify(args.server.resolve(strict=True), args.version, Path(temp).resolve())
