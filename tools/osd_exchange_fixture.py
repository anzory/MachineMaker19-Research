"""Reproduce the shared MM-09 OSD exchange fixture without external geometry."""
import hashlib
from pathlib import Path
import struct
import sys


POINTS = ((1, 2, 3), (6, 2, 3), (1, 9, 3), (1, 2, 14))
FACES = ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3))
# Rz(+90 degrees), followed by (20, -30, 50). OSD stores columns.
MATRIX = (0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 20, -30, 50, 1)
PLACED = ((18, -29, 53), (18, -24, 53), (11, -29, 53), (18, -29, 64))


def fixture():
    signature = b"+ The CAM: OpenGL stream file (version 2.00)"
    data = bytearray(signature.ljust(101, b"\0"))
    data.extend(struct.pack("<iB6d16xB16d", 2, 6, 1, 2, 3, 6, 9, 14, 7, *MATRIX))
    data.extend(struct.pack("<B3fBi", 4, .25, .75, .5, 0, 4))
    for face in FACES:
        for index in face:
            data.extend(struct.pack("<B3f", 3, *POINTS[index]))
    data.append(1)
    data.extend(struct.pack("<B6d", 8, 1, 2, 3, 0, 0, 1))
    return bytes(data)


def triangles(raw):
    """Independent check of the order of mode-4 vertices in the fixture and CLI export."""
    sizes = (4, 0, 12, 12, 12, 1, 64, 128, 48, 72, 104)
    offset, mode, vertices = 105, None, []
    while offset < len(raw):
        code = raw[offset]
        offset += 1
        if code == 0:
            mode, = struct.unpack_from("<i", raw, offset)
        elif code == 1:
            mode = None
        elif code == 3 and mode == 4:
            vertices.append(struct.unpack_from("<3f", raw, offset))
        offset += sizes[code]
    if offset != len(raw):
        raise ValueError("Invalid fixture record length")
    return vertices


if __name__ == "__main__":
    data = fixture()
    if len(sys.argv) == 2:
        with Path(sys.argv[1]).open("xb") as target:
            target.write(data)
    print(len(data), hashlib.sha256(data).hexdigest())
