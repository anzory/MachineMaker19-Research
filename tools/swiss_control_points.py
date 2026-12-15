"""Verify local and X1 corner snaps of the synthetic Swiss control cubes."""

from math import cos, radians, sin
from operator import mul

from swiss_control_geometry import CENTER
from swiss_cube_fixture import CORNERS
from swiss_cube_sat import _check_values


def check_control_points(head, angle, branch, records):
    """Check all sixteen local and X1 Snap records and return the corners in X1 order."""
    if branch not in ("fixed", "rotating"):
        raise ValueError(f"Unknown control branch: {branch}")
    if len(records) != 16:
        raise ValueError(f"{branch}: expected sixteen local corner snaps")

    snaps = head[f"{branch}Snaps"]
    preview = snaps["snapPreview"]
    if snaps["snapCount"] != 16 or snaps["hasMoreSnaps"] is not False or len(preview) != 16:
        raise ValueError(f"{branch}: expected the complete sixteen-point preview")

    matrix = head[f"{branch}ToX1"]
    rotation_rows = tuple(matrix[start:start + 3] for start in (0, 4, 8))
    translation = matrix[3:12:4]
    rotating = branch == "rotating"
    shift = 40 if rotating else -30
    c, s = cos(radians(angle)), sin(radians(angle))
    cx, cy, cz = CENTER
    local_normal = (0, 0, 1)
    local_reader_normal = (0, 0, -1)
    expected_normal = (0, -s, c) if rotating else local_normal
    expected_reader_normal = tuple(-value for value in expected_normal)

    positions = []
    for index, (record, sample) in enumerate(zip(records, preview, strict=True)):
        x, y, z = CORNERS[index % len(CORNERS)]
        if index >= len(CORNERS):
            x += shift
        label = f"{branch} snap {index}"
        if (type(record["index"]) is not int or record["index"] != index
                or record["opcode"] != 8 or record["kind"] != "point"):
            raise ValueError(f"{label}: expected an ordered point Snap with opcode 8")

        geometry = record["geometry"]
        _check_values(geometry["position"], (x, y, z), f"{label} local position")
        _check_values(geometry["normal"], local_normal, f"{label} local normal")
        _check_values(record["readerNormal"], local_reader_normal, f"{label} local readerNormal")

        position = tuple(offset + sum(map(mul, row, geometry["position"]))
                         for row, offset in zip(rotation_rows, translation, strict=True))
        normal = tuple(sum(map(mul, row, geometry["normal"])) for row in rotation_rows)
        reader_normal = tuple(sum(map(mul, row, record["readerNormal"])) for row in rotation_rows)
        if rotating:
            dy, dz = 14 + y, z - 5
            expected = (cx + x, cy + c * dy - s * dz, cz + s * dy + c * dz)
        else:
            expected = (cx + x, cy - 5 + y, cz + 15 + z)
        _check_values(position, expected, f"{label} X1 position")
        _check_values(normal, expected_normal, f"{label} X1 normal")
        _check_values(reader_normal, expected_reader_normal, f"{label} X1 readerNormal")

        if (type(sample["index"]) is not int or sample["index"] != index
                or sample["opcode"] != 8 or sample["kind"] != "point"):
            raise ValueError(f"{label}: expected an ordered preview point Snap with opcode 8")
        for field, actual, transformed, independent in (
            ("position", sample["geometry"]["position"], position, expected),
            ("normal", sample["geometry"]["normal"], normal, expected_normal),
            ("readerNormal", sample["readerNormal"], reader_normal, expected_reader_normal),
        ):
            _check_values(actual, independent, f"{label} preview {field} in X1")
            _check_values(actual, transformed, f"{label} preview {field} versus transformed local Snap")
        positions.append(position)

    return positions
