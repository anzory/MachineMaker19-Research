import json
import math
import unittest

from verify_swiss_split_measurements import TEMPLATE, compare_measurements


ANGLES = (0, 45.25, 90)
LANDMARKS = {
    "PU": (2.25, -9.25, 37.75),
    "PV": (2.25, -25.25, 53.75),
    "PW": (2.25, -25.25, 21.75),
}


def load_template():
    return json.loads(TEMPLATE.read_text(encoding="utf-8"))


def complete_measurements():
    data = load_template()
    data["toleranceMm"] = 1e-8
    for step, degrees in zip(data["steps"], ANGLES):
        angle = math.radians(degrees)
        p = (22.75, -25.25 + 32 * math.cos(angle), 37.75 + 32 * math.sin(angle))
        step.update({key: math.dist(p, point) for key, point in LANDMARKS.items()})
    return data


class CompareSplitMeasurementsTests(unittest.TestCase):
    def test_blank_template(self):
        data = load_template()
        self.assertEqual(data["units"], "mm")
        self.assertRegex(data["xmlSha256"], r"^[0-9a-f]{64}$")
        self.assertIsNone(data["toleranceMm"])
        self.assertEqual(
            data["steps"],
            [dict.fromkeys(LANDMARKS) | {"bDeg": angle} for angle in ANGLES],
        )
        result = compare_measurements(data)
        self.assertIsNone(result["matches"])
        self.assertEqual([step["orientation"] for step in result["steps"]], ["incomplete"] * 3)
        self.assertIsNone(result["commonLabels"])
        self.assertEqual([step["compatibleLabels"] for step in result["steps"]], [None] * 3)

    def test_matches_independently_calculated_distances(self):
        result = compare_measurements(complete_measurements())
        self.assertIs(result["matches"], True)
        self.assertIs(result["orientationPatternChanged"], False)
        self.assertEqual([step["bDeg"] for step in result["steps"]], list(ANGLES))
        self.assertEqual(
            [step["orientation"] for step in result["steps"]],
            ["ambiguous", "expected", "expected"],
        )
        self.assertEqual(result["commonLabels"], ["UVW"])
        for step in result["steps"]:
            for key in LANDMARKS:
                self.assertAlmostEqual(step["deltaMm"][key], 0, places=9)
        for flag in ("camVerified", "motionChecked", "chChecked"):
            self.assertIs(result[flag], False)

    def test_detects_swapped_labels_at_last_angle_only(self):
        data = complete_measurements()
        last = data["steps"][-1]
        pv, pw = last["PV"], last["PW"]
        last.update(PV=pw, PW=pv)
        result = compare_measurements(data)
        self.assertIs(result["matches"], False)
        self.assertIs(result["orientationPatternChanged"], True)
        self.assertEqual(
            [step["orientation"] for step in result["steps"]],
            ["ambiguous", "expected", "reversedOrSwapped"],
        )
        self.assertCountEqual(result["steps"][0]["compatibleLabels"], ["UVW", "UWV"])
        self.assertEqual(result["steps"][1]["compatibleLabels"], ["UVW"])
        self.assertEqual(result["steps"][2]["compatibleLabels"], ["UWV"])
        self.assertEqual(result["commonLabels"], [])
        delta = result["steps"][-1]["deltaMm"]
        self.assertAlmostEqual(delta["PV"], pw - pv)
        self.assertAlmostEqual(delta["PW"], pv - pw)

    def test_detects_consistent_cyclic_relabeling(self):
        data = complete_measurements()
        for step in data["steps"]:
            step.update(PU=step["PV"], PV=step["PW"], PW=step["PU"])
        result = compare_measurements(data)
        self.assertIs(result["matches"], False)
        self.assertEqual([step["orientation"] for step in result["steps"]], ["neither"] * 3)
        self.assertCountEqual(result["steps"][0]["compatibleLabels"], ["VWU", "WVU"])
        self.assertEqual(result["steps"][1]["compatibleLabels"], ["VWU"])
        self.assertEqual(result["steps"][2]["compatibleLabels"], ["VWU"])
        self.assertEqual(result["commonLabels"], ["VWU"])

    def test_midpoint_between_u_and_v_at_middle_angle(self):
        data = complete_measurements()
        middle = data["steps"][1]
        midpoint = (middle["PU"] + middle["PV"]) / 2
        error = max(abs(midpoint - middle[key]) for key in ("PU", "PV"))
        self.assertLess(0.05055, error)
        self.assertLess(error, 0.05056)
        middle.update(PU=midpoint, PV=midpoint)
        # The binary midpoint need not be exactly equidistant from both references.
        reference = compare_measurements(data)["steps"][1]["expectedMm"]
        edge = max(abs(midpoint - reference[key]) for key in ("PU", "PV"))
        self.assertAlmostEqual(edge, error, places=12)
        for tolerance, labels, common in (
            (0.05055, [], []),
            (math.nextafter(edge, 0), [], []),
            (edge, ["UVW", "VUW"], ["UVW"]),
            (0.05056, ["UVW", "VUW"], ["UVW"]),
        ):
            with self.subTest(tolerance=tolerance):
                result = compare_measurements(data | {"toleranceMm": tolerance})
                self.assertCountEqual(result["steps"][1]["compatibleLabels"], labels)
                self.assertEqual(result["commonLabels"], common)

    def test_wide_tolerance_makes_both_orientations_plausible(self):
        data = complete_measurements()
        data["toleranceMm"] = 30
        result = compare_measurements(data)
        self.assertIs(result["matches"], True)
        self.assertIsNone(result["orientationPatternChanged"])
        self.assertEqual([step["orientation"] for step in result["steps"]], ["ambiguous"] * 3)
        labels = ["UVW", "UWV", "VUW", "VWU", "WUV", "WVU"]
        for step in result["steps"]:
            self.assertCountEqual(step["compatibleLabels"], labels)
        self.assertCountEqual(result["commonLabels"], labels)

    def test_partial_report_keeps_deltas_without_assuming_a_tolerance(self):
        data = complete_measurements()
        data["toleranceMm"] = None
        data["steps"][1]["PU"] += 0.125
        result = compare_measurements(data)
        self.assertIsNone(result["matches"])
        self.assertIsNone(result["orientationPatternChanged"])
        self.assertAlmostEqual(result["steps"][1]["deltaMm"]["PU"], 0.125)
        self.assertIsNone(result["commonLabels"])
        self.assertEqual([step["compatibleLabels"] for step in result["steps"]], [None] * 3)

    def test_zero_is_a_measurement_and_null_is_incomplete(self):
        data = complete_measurements()
        expected = data["steps"][-1]["PU"]
        for value, matches, orientation in ((0, False, "neither"), (None, None, "incomplete")):
            with self.subTest(value=value):
                data["steps"][-1]["PU"] = value
                result = compare_measurements(data)
                self.assertIs(result["matches"], matches)
                step = result["steps"][-1]
                self.assertEqual(step["orientation"], orientation)
                if value == 0:
                    self.assertAlmostEqual(step["deltaMm"]["PU"], -expected)
                    self.assertEqual(step["compatibleLabels"], [])
                    self.assertEqual(result["commonLabels"], [])
                else:
                    self.assertIsNone(step["compatibleLabels"])
                    self.assertIsNone(result["commonLabels"])
                    self.assertEqual(result["steps"][1]["compatibleLabels"], ["UVW"])

    def test_rejects_invalid_input(self):
        data = complete_measurements()
        for change in (
            {"xmlSha256": "0" * 64},
            {"units": "in"},
            {"steps": data["steps"][::-1]},
            {"toleranceMm": -1},
            {"toleranceMm": math.nan},
            {"toleranceMm": True},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compare_measurements(data | change)

        for value in (-1, math.nan, False):
            first, *remaining = data["steps"]
            steps = [first | {"PV": value}, *remaining]
            with self.subTest(value=value), self.assertRaises(ValueError):
                compare_measurements(data | {"steps": steps})

        del data["steps"][0]["PV"]
        with self.assertRaises(ValueError):
            compare_measurements(data)


if __name__ == "__main__":
    unittest.main()
