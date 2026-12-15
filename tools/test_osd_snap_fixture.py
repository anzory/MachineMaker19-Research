"""Check the serialized snap records and their placed coordinates."""

import hashlib
import struct
import unittest

if __package__:
    from .osd_snap_fixture import fixture
else:
    from osd_snap_fixture import fixture


class OsdSnapFixtureTests(unittest.TestCase):
    def test_records(self):
        data = fixture()
        self.assertEqual(len(data), 701)
        self.assertEqual(data[473], 1)
        self.assertEqual(struct.unpack_from("<B6d", data, 474), (8, 1, 2, 3, 1, 0, 0))
        self.assertEqual(
            struct.unpack_from("<B9d", data, 523), (9, 1, 2, 3, 1, 2, 14, 0, 1, 0)
        )
        self.assertEqual(
            struct.unpack_from("<B13d", data, 596),
            (10, 1, 2, 3, 0, 0, 1, 5, 6, 2, 3, 1, 7, 3),
        )

    def test_placement(self):
        data = fixture()
        self.assertEqual(data[170], 7)
        matrix = struct.unpack_from("<16d", data, 171)

        def place(vector, w):
            return tuple(
                sum(matrix[4 * column + row] * value for column, value in enumerate((*vector, w)))
                for row in range(3)
            )

        point = struct.unpack_from("<6d", data, 475)
        line = struct.unpack_from("<9d", data, 524)
        arc = struct.unpack_from("<13d", data, 597)
        self.assertEqual(place(point[:3], 1), (18, -29, 53))
        self.assertEqual(place(point[3:], 0), (0, 1, 0))
        self.assertEqual(place(line[:3], 1), (18, -29, 53))
        self.assertEqual(place(line[3:6], 1), (18, -29, 64))
        self.assertEqual(place(line[6:], 0), (-1, 0, 0))
        self.assertEqual(place(arc[:3], 1), (18, -29, 53))
        self.assertEqual(place(arc[3:6], 0), (0, 0, 1))
        self.assertEqual(arc[6], 5)
        self.assertEqual(place(arc[7:10], 1), (18, -24, 53))
        self.assertEqual(place(arc[10:], 1), (13, -29, 53))

    def test_digest(self):
        self.assertEqual(
            hashlib.sha256(fixture()).hexdigest(),
            "f0bfa45f3e60d7e44fb7fe05251507ca8b73e8272b906a7b47ee5b62624708eb",
        )
