"""Generate and validate the synthetic cubes for the grouped Swiss control."""

import struct

from swiss_cube_fixture import CORNERS, FACES
from verify_milling_worker import split_pose
from verify_swiss_manual_b_mcp import check_matrix


HEADER = b"+ The CAM: OpenGL stream file (version 2.00)".ljust(101, b"\0") + struct.pack("<i", 2)
BOX = struct.Struct("<B6d16x")
COLORS = ((1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0))
# FACES lists two outward-wound triangles for each side in this order.
SIDE_NORMALS = ((0, 0, -1), (0, 0, 1), (0, -1, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0))


def _cube_body(index, dx=0):
    if not 0 <= index < len(COLORS):
        raise ValueError("Expected a control cube index from 0 to 3")

    corners = tuple((x + dx, y, z) for x, y, z in CORNERS)
    body = bytearray(struct.pack("<BiB3f", 0, 4, 4, *COLORS[index]))
    for face, normal in zip(FACES, (n for n in SIDE_NORMALS for _ in range(2)), strict=True):
        body.extend(struct.pack("<B3f", 2, *normal))
        for corner in face:
            body.extend(struct.pack("<B3f", 3, *corners[corner]))
    body.append(1)
    for corner in corners:
        body.extend(struct.pack("<B6d", 8, *corner, 0, 0, 1))
    return bytes(body)


def control_cube(matrix, index) -> bytes:
    """Encode a 10 mm cube using a flat row-major 4×4 placement matrix."""
    matrix = tuple(matrix)
    if len(matrix) != 16:
        raise ValueError("Expected a flat 4×4 matrix with 16 values")
    columns = (matrix[4 * row + col] for col in range(4) for row in range(4))
    return (HEADER + BOX.pack(6, 0, 0, 0, 10, 10, 10)
            + struct.pack("<B16d", 7, *columns) + _cube_body(index))


def check_control_image(raw, matrix, dx, indices):
    """Validate a grouped image with the second cube shifted along local X."""
    first, second = indices
    content, pose, offset = split_pose(raw)
    if offset != len(HEADER) + BOX.size + 1:
        raise ValueError("Expected the grouped control matrix immediately after the Box")
    check_matrix(pose, matrix, "Grouped control matrix")
    bounds = BOX.pack(6, min(0, dx), 0, 0, max(10, 10 + dx), 10, 10)
    if content[:len(HEADER) + BOX.size] != HEADER + bounds:
        raise ValueError("Incorrect grouped control OSD header or merged Box")
    if content[len(HEADER) + BOX.size:] != _cube_body(first) + _cube_body(second, dx):
        raise ValueError("Incorrect grouped control colors, normals, vertices or Snap records")
