"""Verify Swiss holder localization through stdio without MachineMaker or CAM."""
import argparse
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from swiss_facet_inputs import DIMENSIONS
from swiss_holder_reference import POSITIONS, holder_frames
from verify_exchange import stdio_session
from verify_swiss_manual_b_mcp import LOSSY_INTEGER, check_error, check_matrix, check_number, preview, setup


TOOL = "localize_swiss_holders"
HOLDERS = ("lathe7", "axial11")
ZERO = dict.fromkeys(HOLDERS, (0, 0, 0))
VERSIONS = ("19", "20")


def frames(version, value, positions):
    return holder_frames(
        version, value["initialDeg"], value["designDeg"], value["centerInX1Mm"],
        value["thicknessMm"], *(positions[holder] for holder in HOLDERS),
    )


def origins(matrices):
    return {holder: matrices[holder][3:12:4] for holder in HOLDERS}


def difference(left, right):
    return [a - b for a, b in zip(left, right, strict=True)]


def local_positions(version, value, points):
    bases = frames(version, value, ZERO)
    positions = {}
    for holder in HOLDERS:
        matrix = bases[holder]
        offset = difference(points[holder], matrix[3:12:4])
        positions[holder] = [
            sum(axis * distance for axis, distance in zip(matrix[col:12:4], offset, strict=True))
            for col in range(3)
        ]
    return positions


def single_text_value(coordinate):
    """Find the shortest decimal round-trip of the binary32 holder coordinate."""
    bits = struct.pack("<f", coordinate)
    stored, = struct.unpack("<f", bits)
    for digits in range(1, 10):
        candidate = float(format(stored, f".{digits}g"))
        if struct.pack("<f", candidate) == bits:
            return candidate
    raise ValueError(f"No decimal round-trip for {coordinate!r}")


def invoke(send, value, points):
    return send("tools/call", dict(name=TOOL, arguments=dict(setup=value, points=points)))


def check_pair(actual, expected, label):
    if not isinstance(actual, dict) or set(actual) != set(HOLDERS):
        raise ValueError(f"{label}: expected exactly {HOLDERS}")
    for holder in HOLDERS:
        point = actual[holder]
        if not isinstance(point, list) or len(point) != 3:
            raise ValueError(f"{label}.{holder}: expected three coordinates")
        for axis, measured, wanted in zip("xyz", point, expected[holder], strict=True):
            check_number(measured, wanted, f"{label}.{holder}.{axis}")


def verify_case(send, version, label, value, points, expected=None, xml=None, changed=None):
    label = f"v{version}/{label}"
    result = invoke(send, value, dict(points, frame="X1", units="mm"))
    if result.get("isError", False):
        raise ValueError(f"{label}: unexpected MCP error {result['content']}")
    body = json.loads(result["content"][0]["text"])
    metadata = dict(schema="mm.swiss-holder-localization/1", template="Type A (X2 - Y)",
                    frame="X1", units="mm")
    for field, wanted in metadata.items():
        if body[field] != wanted:
            raise ValueError(f"{label}.{field}: expected {wanted!r}, received {body[field]!r}")
    for field in ("camVerified", "motionChecked", "chChecked"):
        if body[field] is not False:
            raise ValueError(f"{label}.{field}: expected false")
    check_number(body["effectiveDeg"], value["initialDeg"] - value["designDeg"], label)

    calculated = local_positions(version, value, points)
    if expected is not None:
        check_pair(calculated, expected, f"{label}.referenceInverse")
    else:
        expected = calculated
    if xml is None:
        xml = {holder: [single_text_value(coordinate) for coordinate in expected[holder]]
               for holder in HOLDERS}
    candidate = body["xmlCandidate"]
    observed_change = any(candidate["holderPositionsMm"][holder] != body["holderPositionsMm"][holder]
                          for holder in HOLDERS)
    if candidate["changed"] is not observed_change or (changed is not None and observed_change != changed):
        raise ValueError(f"{label}.xmlCandidate.changed: unexpected value {candidate['changed']!r}")

    for name, response, positions in (("double", body, expected), ("xmlCandidate", candidate, xml)):
        stage = f"{label}.{name}"
        matrices = frames(version, value, positions)
        reconstructed = origins(matrices)
        delta = {holder: difference(reconstructed[holder], points[holder]) for holder in HOLDERS}
        check_pair(response["holderPositionsMm"], positions, f"{stage}.holderPositionsMm")
        check_pair(response["reconstructedInX1Mm"], reconstructed, f"{stage}.reconstructedInX1Mm")
        check_pair(response["deltaInX1Mm"], delta, f"{stage}.deltaInX1Mm")

        forward = preview(send, dict(value, holderPositionsMm=response["holderPositionsMm"]), stage)
        check_pair(response["reconstructedInX1Mm"], origins(forward), f"{stage}.preview")
        for holder, matrix in matrices.items():
            check_matrix(forward[holder], matrix, f"{stage}.preview.{holder}")


def verify_version(send, version):
    # Independent reference from @anzory in Research #1, comment 7709734598.
    verify_case(send, version, "negative right angle", setup(0, 90, center=[0, 0, 0]),
                dict(lathe7=[6.75, -4.25, 5.5], axial11=[-8.25, 9.5, -7.125]),
                dict(zip(HOLDERS, POSITIONS[0], strict=True)), changed=False)
    for index, profile in enumerate((0, 0, 1, 2)):
        center, thickness, angles, _, _ = DIMENSIONS[index]
        value = setup(*angles, thickness, center)
        positions = dict(zip(HOLDERS, POSITIONS[profile], strict=True))
        xml = dict(positions, axial11=(89.99902, 0.1, -89.99902)) if profile == 2 else positions
        verify_case(send, version, f"holder profile {index + 1}", value,
                    origins(frames(version, value, positions)), positions, xml,
                    changed=True if profile == 2 else None)

    for value, points in (
        (setup(61.5, 23.25), dict(lathe7=[5.125, -7.375, 0.25], axial11=[-4.25, 30.75, -16.5])),
        (setup(12.5, 73.75, 23.75, [-8.75, 43.5, -11.125]),
         dict(lathe7=[-14.25, 3.125, 9.5], axial11=[-8.5, 48.75, -17.25])),
    ):
        verify_case(send, version, f"arbitrary points {value}", value, points, changed=True)

    value = setup(0, 0, center=[0, 0, 0])
    verify_case(send, version, "zero angles, center and holder coordinates", value,
                origins(frames(version, value, ZERO)), ZERO, ZERO, changed=False)
    positions = dict(zip(HOLDERS, POSITIONS[2], strict=True))
    xml = dict(positions, axial11=(89.99902, 0.1, -89.99902))
    verify_case(send, version, "XML rounding at zero angles and center", value,
                origins(frames(version, value, positions)), positions, xml, changed=True)


def verify_precision(send):
    value = setup(0, 0, center=[0, 0, 0])
    points = dict(frame="X1", units="mm", lathe7=[3, -1, -2], axial11=[-5, -4, -6])
    for holder in HOLDERS:
        for axis in range(3):
            point = list(points[holder])
            point[axis] = LOSSY_INTEGER
            request = points | {holder: point}
            check_error(invoke(send, value, request), "SWISS_HOLDER_PRECISION", request)
    result = invoke(send, value, points)
    if result.get("isError", False):
        raise ValueError(f"Localization failed after precision errors: {result['content']}")
    body = json.loads(result["content"][0]["text"])
    check_pair(body["holderPositionsMm"], dict(lathe7=[1, 2, 3], axial11=[4, 5, 6]), "local")
    check_pair(body["reconstructedInX1Mm"], points, "reconstructed")


def verify_errors(send):
    value = setup(45, 0)
    points = dict(ZERO, frame="X1", units="mm")
    invalid_points = [
        None, [], {}, dict(points, frame="x1"), dict(points, units="inch"),
        dict(points, counter11=[0, 0, 0]), dict(points, lathe7=[0, 0]),
        dict(points, axial11=[0, 0, 0, 0]), dict(points, lathe7=[0, True, 0]),
        dict(points, axial11=[0, 0, "0"]), dict(points, lathe7=[None, 0, 0]),
        *({key: coordinate for key, coordinate in points.items() if key != omitted}
          for omitted in points),
    ]
    cases = [("SWISS_B_FORMAT", dict(value, holderPositionsMm=ZERO), points)]
    cases.extend(("SWISS_HOLDER_FORMAT", value, invalid) for invalid in invalid_points)
    for code, request_setup, request_points in cases:
        check_error(invoke(send, request_setup, request_points), code, (request_setup, request_points))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="Local MachineMakerMcp DLL")
    server = parser.parse_args().server.resolve(strict=True)
    original_directory = Path.cwd()
    with TemporaryDirectory(prefix="mm-swiss-holder-inverse-") as temp:
        root = Path(temp).resolve()
        try:
            os.chdir(root)
            with stdio_session(server, root / "absent") as send:
                tool, = [tool for tool in send("tools/list", {})["tools"] if tool["name"] == TOOL]
                schema = tool["inputSchema"]
                if (set(schema["properties"]) != {"setup", "points"}
                        or set(schema["required"]) != {"setup", "points"}
                        or tool["annotations"]["readOnlyHint"] is not True):
                    raise ValueError("Unexpected Swiss holder localization input schema or annotation")
                verify_precision(send)
                verify_errors(send)
                for version in VERSIONS:
                    verify_version(send, version)
            if list(root.iterdir()):
                raise ValueError("Swiss holder localization created files in the sandbox")
        finally:
            os.chdir(original_directory)
    print("Swiss holder localization matches both fixture versions and the forward preview")


if __name__ == "__main__":
    main()
