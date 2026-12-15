"""Independent byte and snap-coordinate oracle for the rigid OSD pose."""

import hashlib
import struct
import unittest

if __package__:
    from .osd_snap_fixture import fixture
else:
    from osd_snap_fixture import fixture


MATRIX_OFFSET = 171
MATRIX_FORMAT = "<16d"
DELTA = (
    (1, 0, 0, 7),
    (0, 0, -1, -11),
    (0, 1, 0, 13),
    (0, 0, 0, 1),
)
POSE = (
    (0, -1, 0, 27),
    (0, 0, -1, -61),
    (1, 0, 0, -17),
    (0, 0, 0, 1),
)


def _matrix(data):
    columns = struct.unpack_from(MATRIX_FORMAT, data, MATRIX_OFFSET)
    return tuple(tuple(columns[4 * c + r] for c in range(4)) for r in range(4))


def _multiply(left, right):
    return tuple(
        tuple(sum(a * b for a, b in zip(row, column)) for column in zip(*right))
        for row in left
    )


def expected() -> bytes:
    """Return a fresh fixture with only its column-major Matrix payload replaced."""
    data = bytearray(fixture())
    matrix = _multiply(DELTA, _matrix(data))
    struct.pack_into(
        MATRIX_FORMAT, data, MATRIX_OFFSET,
        *(value or 0.0 for column in zip(*matrix) for value in column),
    )
    return bytes(data)


def _snaps(data, matrix, normal_sign=1):
    def place(vector, w):
        return tuple(sum(a * b for a, b in zip(row, (*vector, w))) for row in matrix[:3])

    def normal(vector):
        return place(tuple(normal_sign * component for component in vector), 0)

    point = struct.unpack_from("<6d", data, 475)
    line = struct.unpack_from("<9d", data, 524)
    arc = struct.unpack_from("<13d", data, 597)
    return (
        (place(point[:3], 1), normal(point[3:])),
        (place(line[:3], 1), place(line[3:6], 1), normal(line[6:])),
        (place(arc[:3], 1), normal(arc[3:6]), arc[6],
         place(arc[7:10], 1), place(arc[10:], 1)),
    )


class OsdPoseTests(unittest.TestCase):
    def test_matrix_payload(self):
        source = fixture()
        data = expected()
        self.assertEqual(len(data), 701)
        self.assertEqual(
            hashlib.sha256(data).hexdigest(),
            "0ad2e3d523d0650dc7f7978508f004918bceabe8bdb0033b490582250541c9d5",
        )
        self.assertEqual(data[MATRIX_OFFSET - 1], 7)
        self.assertEqual(_matrix(data), POSE)
        manual_payload = struct.pack(
            MATRIX_FORMAT, 0, 0, 1, 0, -1, 0, 0, 0, 0, -1, 0, 0, 27, -61, -17, 1
        )
        end = MATRIX_OFFSET + len(manual_payload)
        self.assertEqual(data, source[:MATRIX_OFFSET] + manual_payload + source[end:])

    def test_snap_positions_and_normals(self):
        data = expected()
        self.assertEqual(tuple(data[offset] for offset in (474, 523, 596)), (8, 9, 10))
        self.assertEqual(
            _snaps(data, _matrix(data)),
            (
                ((25, -64, -16), (0, 0, 1)),
                ((25, -64, -16), (25, -75, -16), (-1, 0, 0)),
                ((25, -64, -16), (0, -1, 0), 5, (25, -64, -11), (20, -64, -16)),
            ),
        )
        self.assertEqual(
            _snaps(data, _matrix(data), normal_sign=-1),
            (
                ((25, -64, -16), (0, 0, -1)),
                ((25, -64, -16), (25, -75, -16), (1, 0, 0)),
                ((25, -64, -16), (0, 1, 0), 5, (25, -64, -11), (20, -64, -16)),
            ),
        )

    def test_wrong_order_and_double_transform(self):
        source = fixture()
        original = _matrix(source)
        wrong_order = _multiply(original, DELTA)
        double_matrix = _multiply(POSE, original)
        for matrix, point in ((wrong_order, (34, -22, 65)), (double_matrix, (56, -114, 1))):
            with self.subTest(matrix=matrix):
                wrong_snaps = _snaps(source, matrix)
                self.assertEqual(wrong_snaps[0][0], point)
                self.assertNotEqual(wrong_snaps, _snaps(source, POSE))


if __name__ == "__main__":
    unittest.main()
