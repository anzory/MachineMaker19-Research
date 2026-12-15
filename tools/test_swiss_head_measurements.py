import math
import unittest

from verify_swiss_head_measurements import compare_measurements


def rotate_x(point, degrees):
    x, y, z = point
    angle = math.radians(degrees)
    cosine, sine = math.cos(angle), math.sin(angle)
    return x, y * cosine - z * sine, y * sine + z * cosine


def synthetic_measurements(last_b_deg=52, roll_deg=27):
    fixed_points = {
        "F0": (-17.5, -30.25, 52.75),
        "F1": (-7.5, -30.25, 52.75),
        "F3": (-17.5, -20.25, 52.75),
    }
    center = (12.5, -25.25, 37.75)
    steps = []
    for x1, y1, b in ((0, 0, 45.25), (25.5, 0, 45.25),
                      (25.5, 32, 45.25), (25.5, 32, 52)):
        radius = rotate_x((50, 14, 5), last_b_deg if b == 52 else b)
        local_points = {
            **fixed_points,
            "R5": tuple(c + r for c, r in zip(center, radius)),
        }
        points = {}
        for name, point in local_points.items():
            x, y, z = rotate_x(point, roll_deg)
            points[name] = [x + 103 + x1, y - 41 + y1, z + 18]
        steps.append({"x1Mm": x1, "y1Mm": y1, "bDeg": b, "points": points})
    return {
        "frame": "Base",
        "units": "mm",
        "manifestSha256": "216f5b201474d4660f3b2452bf9c72493904994241c062a8a0ca1cb3bac228d5",
        "steps": steps,
    }


class CompareMeasurementsTests(unittest.TestCase):
    def assert_measurements_differ(self, data):
        result = compare_measurements(data)
        self.assertIs(result["matches"], False)
        self.assertTrue(result["differences"])

    def test_accepts_translated_and_rolled_head(self):
        for roll in (27, -90, 163.25):
            with self.subTest(roll=roll):
                result = compare_measurements(synthetic_measurements(roll_deg=roll))
                self.assertIs(result["matches"], True)
                self.assertEqual(result["differences"], [])
                self.assertAlmostEqual(result["r5ChordMm"], 1.750354828577)
                for flag in ("absoluteHomeChecked", "camVerified", "motionChecked", "chChecked"):
                    self.assertIs(result[flag], False)

    def test_requires_the_pinned_frame_and_all_four_observations(self):
        data = synthetic_measurements()
        for change in (dict(frame="X1"), dict(units="in"), dict(manifestSha256="0" * 64),
                       dict(steps=data["steps"][:3]), dict(steps=data["steps"][::-1])):
            with self.assertRaises(ValueError):
                compare_measurements(data | change)
        for value in (False, float("nan"), float("inf"), "0"):
            data["steps"][0]["points"]["F0"][1] = value
            with self.assertRaises(ValueError):
                compare_measurements(data)

    def test_rejects_reversed_and_collapsed_fixed_edges(self):
        for name in ("F1", "F3"):
            data = synthetic_measurements()
            points = data["steps"][0]["points"]
            points[name] = list(points["F0"])
            if name == "F1":
                points[name][0] -= 10
            self.assert_measurements_differ(data)

    def test_rejects_fixed_points_moving_with_b(self):
        data = synthetic_measurements()
        for name in ("F0", "F1", "F3"):
            data["steps"][3]["points"][name][2] += 1
        self.assert_measurements_differ(data)

    def test_rejects_reverse_b_rotation_with_same_chord(self):
        forward = synthetic_measurements()
        reverse = synthetic_measurements(last_b_deg=45.25 - 6.75)
        start = forward["steps"][2]["points"]["R5"]
        end_forward = forward["steps"][3]["points"]["R5"]
        end_reverse = reverse["steps"][3]["points"]["R5"]
        self.assertAlmostEqual(math.dist(start, end_forward), math.dist(start, end_reverse))
        differences = compare_measurements(reverse)["differences"]
        self.assertIn((3, "r5DeltaInX1Mm"), [(d["step"], d["field"]) for d in differences])

    def test_rejects_wrong_y_travel(self):
        data = synthetic_measurements()
        for step in data["steps"][2:]:
            for point in step["points"].values():
                point[1] -= 2
        self.assert_measurements_differ(data)


if __name__ == "__main__":
    unittest.main()
