"""Compare measured landmark distances with the split Type A fixture at three static poses."""

import argparse
import json
from itertools import permutations
from math import cos, isfinite, radians, sin, sqrt
from pathlib import Path

from step_confirmation import unique


TEMPLATE = Path(__file__).resolve().parents[1] / "contracts/swiss/type-a-split-measurements.json"
XML_SHA256 = "f41a000b8cec0da2307e2ae723a8fd3c4dea393b04b1929e7e9f5106a3ec79ad"
ANGLES = (0, 45.25, 90)
PAIRS = ("PU", "PV", "PW")
LABELS = tuple("".join(order) for order in permutations("UVW"))


def _reference(angle):
    # The outer faces are 20.5 mm apart. In the YZ plane P has radius 32,
    # while U, V and W have radius 16 and angles 0, +90 and -90 degrees.
    theta = radians(angle)
    baseline = 20.5**2 + 32**2 + 16**2
    projections = (cos(theta), sin(theta), -sin(theta))
    return {name: sqrt(baseline - 2*32*16*component)
            for name, component in zip(PAIRS, projections, strict=True)}


def _reading(value, name):
    if value is not None and (type(value) not in (int, float) or not isfinite(value) or value < 0):
        raise ValueError(f"{name} must be a nonnegative finite number in mm or null")
    return value


def _step(row, angle, tolerance):
    if (not isinstance(row, dict) or set(row) != {"bDeg", *PAIRS}
            or type(row["bDeg"]) not in (int, float) or row["bDeg"] != angle):
        raise ValueError(f"Expected bDeg={angle} and PU, PV, PW")
    measured = {name: _reading(row[name], f"{angle} deg {name}") for name in PAIRS}
    expected = _reference(angle)
    delta = {name: None if value is None else value - expected[name] for name, value in measured.items()}
    orientation = "incomplete"
    matches = None
    labels = None
    if tolerance is not None and None not in measured.values():
        # A code lists the candidate reference labels in measured PU, PV, PW order.
        labels = [order for order in LABELS
                  if all(abs(measured[key] - expected["P" + label]) <= tolerance
                         for key, label in zip(PAIRS, order, strict=True))]
        matches = "UVW" in labels
        # Changing the sign of B and exchanging the two fixed landmarks
        # are indistinguishable by these three distances.
        reversed_fit = "UWV" in labels
        orientation = {(True, False): "expected", (False, True): "reversedOrSwapped",
                       (True, True): "ambiguous", (False, False): "neither"}[matches, reversed_fit]
    return dict(bDeg=angle, expectedMm=expected, measuredMm=measured, deltaMm=delta,
                matches=matches, orientation=orientation, compatibleLabels=labels)


def compare_measurements(data):
    if (not isinstance(data, dict) or set(data) != {"xmlSha256", "units", "toleranceMm", "steps"}
            or data["xmlSha256"] != XML_SHA256 or data["units"] != "mm"
            or not isinstance(data["steps"], list) or len(data["steps"]) != len(ANGLES)):
        raise ValueError("Expected the split Type A XML hash, mm, toleranceMm and three steps")
    tolerance = _reading(data["toleranceMm"], "toleranceMm")
    steps = [_step(row, angle, tolerance) for row, angle in zip(data["steps"], ANGLES, strict=True)]
    matches = None if any(s["matches"] is None for s in steps) else all(s["matches"] for s in steps)
    common = None if matches is None else [
        order for order in LABELS if all(order in s["compatibleLabels"] for s in steps)]
    # Zero degrees has no handedness. Compare only the two nonzero observations.
    a, b = (s["orientation"] for s in steps[1:])
    decisive = {"expected", "reversedOrSwapped"}
    changed = a != b if a in decisive and b in decisive else None
    return dict(xmlSha256=XML_SHA256, units="mm", toleranceMm=tolerance, steps=steps,
                matches=matches, commonLabels=common, orientationPatternChanged=changed, absoluteHomeChecked=False,
                camVerified=False, motionChecked=False, chChecked=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", type=Path)
    args = parser.parse_args()
    try:
        data = json.loads(args.measurements.read_bytes(), object_pairs_hook=unique)
        report = compare_measurements(data)
    except (OSError, ValueError, OverflowError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, allow_nan=False, indent=2))
    if report["matches"] is None:
        return 3
    return 0 if report["matches"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
