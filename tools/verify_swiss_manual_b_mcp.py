"""Verify preview_swiss_manual_b against the Swiss MM-05 and MM-08 contracts."""
import argparse
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from verify_exchange import stdio_session
from verify_swiss_sockets import CASES, verify as predict_sockets


FIXTURES = Path(__file__).resolve().parents[1] / "contracts" / "swiss"
TOOL = "preview_swiss_manual_b"
# Keep this an int so json.dumps sends the exact decimal digits to the server.
LOSSY_INTEGER = 2**53 + 1
CENTER = [12.5, -25.25, 37.75]
POSE_KEYS = {"axisB": "AxisB", "lathe7": "Lathe7", "axial11": "Axial11"}
IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


def setup(initial, design, thickness=10, center=CENTER):
    return dict(initialDeg=initial, designDeg=design, centerInX1Mm=center,
                thicknessMm=thickness)


def invoke(send, value):
    return send("tools/call", dict(name=TOOL, arguments=dict(setup=value)))


def check_number(actual, expected, label):
    if type(actual) not in (int, float) or not math.isclose(
        actual, expected, rel_tol=0, abs_tol=1e-8
    ):
        raise ValueError(f"{label}: expected {expected}, received {actual!r}")


def check_matrix(actual, expected, label):
    if not isinstance(actual, list) or len(actual) != 16:
        raise ValueError(f"{label}: expected 16 row-major matrix entries")
    for index, (value, wanted) in enumerate(zip(actual, expected, strict=True)):
        check_number(value, wanted, f"{label}[{index}]")


def preview(send, value, label):
    result = invoke(send, value)
    if result.get("isError", False):
        raise ValueError(f"{label}: unexpected MCP error {result['content']}")
    body = json.loads(result["content"][0]["text"])
    metadata = dict(schema="mm.swiss-manual-b/1", template="Type A (X2 - Y)",
                    frame="X1", units="mm")
    for field, expected in metadata.items():
        if body[field] != expected:
            raise ValueError(f"{label}: expected {field}={expected!r}, received {body[field]!r}")
    for field in ("camVerified", "motionChecked", "chChecked"):
        if body[field] is not False:
            raise ValueError(f"{label}: expected {field}=false")
    angle = value["initialDeg"] - value["designDeg"]
    check_number(body["effectiveDeg"], angle, f"{label}.effectiveDeg")
    check_matrix(body["fixedTransform"], IDENTITY, f"{label}.fixedTransform")
    check_matrix(body["rotatingTransform"], rotate_about_center(angle, value["centerInX1Mm"]),
                 f"{label}.rotatingTransform")
    return body


def rotate_about_center(angle, center):
    _, y, z = center
    theta = math.radians(angle)
    c, s = math.cos(theta), math.sin(theta)
    return [1, 0, 0, 0,
            0, c, -s, y - c*y + s*z,
            0, s, c, z - s*y - c*z,
            0, 0, 0, 1]


def multiply(left, right):
    return [sum(left[row*4 + k] * right[k*4 + col] for k in range(4))
            for row in range(4) for col in range(4)]


def verify_reference(send, folder):
    poses = json.loads((folder / "poses.json").read_text(encoding="utf-8-sig"))
    for pose in poses:
        label = f"{folder.name}/{pose['File']}"
        body = preview(send, setup(pose["Initial"], pose["Design"]), label)
        for field, source in POSE_KEYS.items():
            check_matrix(body[field], pose[source], f"{label}.{field}")

    readback = [dict(pose, Thickness=thickness, X1TurnNumbers=[7],
                     BTools1Numbers=[11], BTools2Numbers=[])
                for pose in poses for initial, design, thickness in sorted(CASES)
                if (pose["Initial"], pose["Design"]) == (initial, design)]
    for prediction in predict_sockets(readback, poses):
        value = setup(prediction["initial"], prediction["design"], prediction["thickness"])
        label = f"{folder.name}/MM-08 {value}"
        body = preview(send, value, label)
        check_matrix(body["predictedCounter11"], prediction["predictedCounterInX1"], label)
    return next(pose for pose in poses if pose["Initial"] == pose["Design"] == 0)


def verify_other_poses(send, zero_pose):
    for value in (setup(61.5, 23.25), setup(12.5, 73.75),
                  setup(68.25, 15, 23.75, [-8.75, 43.5, -11.125])):
        label = str(value)
        body = preview(send, value, label)
        angle = value["initialDeg"] - value["designDeg"]
        center = value["centerInX1Mm"]
        transform = rotate_about_center(angle, center)
        expected = {}
        for field in ("axisB", "axial11"):
            zero = zero_pose[POSE_KEYS[field]].copy()
            for index, old, new in zip((3, 7, 11), CENTER, center, strict=True):
                zero[index] += new - old
            expected[field] = multiply(transform, zero)

        # Express the counter socket in the main axial socket's local frame.
        counter_relative = [0, 1, 0, 0,
                            1, 0, 0, 0,
                            0, 0, -1, value["thicknessMm"],
                            0, 0, 0, 1]
        expected["predictedCounter11"] = multiply(expected["axial11"], counter_relative)
        expected["lathe7"] = zero_pose["Lathe7"]
        for field, matrix in expected.items():
            check_matrix(body[field], matrix, f"{label}.{field}")


def verify_negative_angle(send):
    # Independent X1 coordinates from @anzory, Research #1 comment 7702792343.
    body = preview(send, setup(12.5, 73.75), "negative angle cross-check")
    fixed, main, counter = (body[name][3:12:4] for name in ("lathe7", "axial11", "predictedCounter11"))
    offset = [b-a for a, b in zip(main, counter, strict=True)]
    for actual, expected in ((fixed, (3, -1, -2)),
                             (main, (10.5, -28.361169036, 37.183760449)),
                             (counter, (10.5, -37.128436593, 32.373872760)),
                             (offset, (0, -8.767267557, -4.809887689))):
        if any(abs(a-b) > 5.01e-10 for a, b in zip(actual, expected, strict=True)):
            raise ValueError(f"Different nine-place X1 values: {actual!r} vs {expected!r}")


def check_error(result, code, request):
    diagnostics = "\n".join(item.get("text", "") for item in result["content"])
    if result.get("isError") is not True or not re.search(rf"\b{code}\b", diagnostics):
        raise ValueError(f"{request!r}: expected {code}, received {result!r}")


def verify_precision(send):
    value = setup(45.25, 12.5)
    dimensions = [dict(value, thicknessMm=LOSSY_INTEGER)]
    for axis in range(3):
        center = list(value["centerInX1Mm"])
        center[axis] = LOSSY_INTEGER
        dimensions.append(dict(value, centerInX1Mm=center))
    for request in dimensions:
        check_error(invoke(send, request), "SWISS_DIMENSION_PRECISION", request)

    positions = dict(lathe7=[1, 2, 3], axial11=[4, 5, 6])
    for holder in positions:
        for axis in range(3):
            point = list(positions[holder])
            point[axis] = LOSSY_INTEGER
            request = dict(value, holderPositionsMm=positions | {holder: point})
            check_error(invoke(send, request), "SWISS_HOLDER_PRECISION", request)
    result = preview(send, dict(value, holderPositionsMm=positions), "after precision errors")
    if "xmlPrecisionErrors" in result:
        raise ValueError("Unexpected XML warning for exact dimensions and holder positions")
    check_number(result["lathe7"][3], 3, "lathe7 X in X1")


def verify_errors(send):
    valid = setup(45, 0)
    format_cases = [
        None, [], {}, dict(valid, unexpected=1), dict(valid, initialDeg="45"),
        dict(valid, designDeg=True), dict(valid, centerInX1Mm=[0, 0]),
        dict(valid, centerInX1Mm=[0, 0, None]), dict(valid, thicknessMm="10"),
    ]
    range_cases = [
        dict(valid, initialDeg=-0.01), dict(valid, initialDeg=90.01),
        dict(valid, designDeg=-0.01), dict(valid, designDeg=90.01),
        dict(valid, thicknessMm=0), dict(valid, thicknessMm=-1),
    ]
    for code, cases in (("SWISS_B_FORMAT", format_cases), ("SWISS_B_RANGE", range_cases)):
        for value in cases:
            check_error(invoke(send, value), code, value)


def check_schema(schema):
    properties = schema["properties"]
    if set(properties) not in ({"setup"}, {"setup", "basePose"}) or schema["required"] != ["setup"]:
        raise ValueError("Unexpected Swiss input schema")
    if "basePose" in properties and properties["basePose"].get("default", False) is not None:
        raise ValueError("basePose must default to null")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="Local MachineMakerMcp DLL")
    args = parser.parse_args()
    with TemporaryDirectory() as temp, stdio_session(args.server, Path(temp) / "absent") as send:
        tool, = [t for t in send("tools/list", {})["tools"] if t["name"] == TOOL]
        check_schema(tool["inputSchema"])
        zero_pose = verify_reference(send, FIXTURES / "v19")
        verify_reference(send, FIXTURES / "v20")
        verify_other_poses(send, zero_pose)
        verify_negative_angle(send)
        verify_precision(send)
        verify_errors(send)
        recovered = preview(send, setup(90, 90), "after errors")
        check_matrix(recovered["axial11"], zero_pose["Axial11"], "equal angles after errors")
    print("Swiss manual B preview matches MM-05 and MM-08 and rejects invalid setups")


if __name__ == "__main__":
    main()
