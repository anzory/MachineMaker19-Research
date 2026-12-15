"""Encode the Swiss test cube as an OSD version 2 stream."""

import struct


CORNERS = (
    (0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0),
    (0, 0, 10), (10, 0, 10), (10, 10, 10), (0, 10, 10),
)
FACES = (
    (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
    (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
)


def cube_osd(matrix) -> bytes:
    """Return the OSD stream for a flat row-major 4×4 placement matrix."""
    matrix = tuple(matrix)
    if len(matrix) != 16:
        raise ValueError("Expected a flat 4×4 matrix with 16 values")

    # OSD stores matrix columns consecutively.
    stored_matrix = tuple(matrix[4 * row + col] for col in range(4) for row in range(4))
    signature = b"+ The CAM: OpenGL stream file (version 2.00)"
    data = bytearray(signature.ljust(101, b"\0"))
    data.extend(struct.pack("<iB6d16xB16d", 2, 6, 0, 0, 0, 10, 10, 10, 7, *stored_matrix))
    data.extend(struct.pack("<B3fBi", 4, .25, .75, .5, 0, 4))
    for face in FACES:
        for index in face:
            data.extend(struct.pack("<B3f", 3, *CORNERS[index]))
    data.append(1)
    for corner in CORNERS:
        data.extend(struct.pack("<B6d", 8, *corner, 0, 0, 1))
    return bytes(data)
