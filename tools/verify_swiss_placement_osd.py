"""Apply Swiss X1 preview matrices to fresh synthetic OSD copies and read them with MachineCore."""
import argparse
import json
import math
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch

from verify_base_points import HEAD, SLIDE, saved_points, tetrahedron
from verify_exchange import stdio_session
from verify_milling_worker import check_image, split_pose
from verify_swiss_manual_b_mcp import check_matrix, setup
from verify_swiss_placements_mcp import check_point, fixture, place


def inspect(send, path, raw, expected):
    with path.open("xb") as stream:
        stream.write(raw)
    response = send("tools/call", dict(name="inspect_osd", arguments=dict(path=str(path))))
    if response.get("isError"):
        raise ValueError(f"{path.name}: {response['content']}")
    report = json.loads(response["content"][0]["text"])
    if report["vertices"] != 12 or path.read_bytes() != raw:
        raise ValueError(f"Incorrect vertex count or modified file: {path.name}")
    check_matrix(report["matrixRowMajor"], expected, path.name)
    return report["matrixRowMajor"]


def verify(send, root):
    neutral = fixture()
    sources = {}
    for part in neutral["placements"]:
        branch = part["branch"]
        matrix = part["matrixRowMajor"]
        raw = tetrahedron(HEAD if branch == "rotating" else SLIDE, matrix)
        path = root / f"{branch}.osd"
        part["matrixRowMajor"] = inspect(send, path, raw, matrix)
        sources[part["nodeId"]] = path, raw, saved_points(raw, [])

    cases = [setup(a, b) for a, b in ((0, 0), (45, 0), (90, 0), (12.5, 73.75), (90, 90))]
    cases.append(setup(68.25, 15, 23.75, [-8.75, 43.5, -11.125]))
    maximum = 0
    count = 0
    for index, value in enumerate(cases):
        report = place(send, value, neutral)
        angle = math.radians(value["initialDeg"] - value["designDeg"])
        c, s = math.cos(angle), math.sin(angle)
        _, cy, cz = value["centerInX1Mm"]
        for source, output in zip(neutral["placements"], report["placements"], strict=True):
            branch = source["branch"]
            if output["nodeId"] != source["nodeId"] or output["branch"] != branch:
                raise ValueError("Placement assignment changed")
            path, raw, before = sources[source["nodeId"]]
            body, _, offset = split_pose(raw)
            matrix = output["matrixRowMajor"]
            data = bytearray(raw)
            struct.pack_into("<16d", data, offset, *(matrix[4*r+k] for k in range(4) for r in range(4)))
            target = root / f"{branch}-{index}.osd"
            inspect(send, target, data, matrix)
            saved = target.read_bytes()
            if not check_image(saved, body, matrix) or path.read_bytes() != raw:
                raise ValueError("Missing matrix or modified source")
            if branch == "fixed" and saved != raw:
                raise ValueError("The fixed part must stay byte-identical")
            for (x, y, z), actual in zip(before, saved_points(saved, []), strict=True):
                expected = (x, y, z)
                if branch == "rotating":
                    expected = (x, cy+c*(y-cy)-s*(z-cz), cz+s*(y-cy)+c*(z-cz))
                check_point(actual, expected, target.name)
                maximum = max(maximum, *(abs(a-b) for a, b in zip(actual, expected, strict=True)))
                count += 3
    print(f"{count} X1 coordinates, max error {maximum} mm, fixed OSD unchanged")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp, patch.dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp):
        with stdio_session(args.server.resolve(strict=True), args.installation.resolve(strict=True)) as send:
            verify(send, Path(temp).resolve())


if __name__ == "__main__":
    main()
