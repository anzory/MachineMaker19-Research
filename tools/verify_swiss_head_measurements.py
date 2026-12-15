"""Compare four supplied sets of Base coordinates with the synthetic Type A reference."""

import argparse
import json
from math import dist, hypot, isfinite
from pathlib import Path

from step_confirmation import unique
from swiss_cube_sat import _check_values


REFERENCE = Path(__file__).resolve().parents[1] / "contracts/swiss/type-a-head-checkpoints.json"
TOLERANCE_MM = 0.001
AXES = ("x1Mm", "y1Mm", "bDeg")


def _sub(p, q):
    return [a - b for a, b in zip(p, q, strict=True)]


def _observations(data, reference):
    if (not isinstance(data, dict) or set(data) != {"frame", "units", "manifestSha256", "steps"}
            or data["frame"] != "Base" or data["units"] != "mm"
            or data["manifestSha256"] != reference["manifestSha256"]
            or not isinstance(data["steps"], list) or len(data["steps"]) != len(reference["steps"])):
        raise ValueError("Expected the four Type A checkpoints in Base, mm, with the control manifest hash")
    for i, (row, target) in enumerate(zip(data["steps"], reference["steps"], strict=True)):
        if not isinstance(row, dict) or set(row) != {*AXES, "points"}:
            raise ValueError(f"steps[{i}]: expected x1Mm, y1Mm, bDeg and points")
        _check_values([row[k] for k in AXES], [target[k] for k in AXES], f"steps[{i}] axes")
        points = row["points"]
        if not isinstance(points, dict) or points.keys() != reference["anchors"].keys():
            raise ValueError(f"steps[{i}]: expected F0, F1, F3 and R5")
        for name, point in points.items():
            if (not isinstance(point, list) or len(point) != 3
                    or any(type(v) not in (int, float) or not isfinite(v) for v in point)):
                raise ValueError(f"steps[{i}].points.{name}: expected three finite coordinates")
        yield points


def compare_measurements(data):
    reference = json.loads(REFERENCE.read_bytes(), object_pairs_hook=unique)
    observations = list(_observations(data, reference))
    differences = []
    result = dict(matches=False, toleranceMm=TOLERANCE_MM, differences=differences,
                  absoluteHomeChecked=False, camVerified=False, motionChecked=False, chChecked=False)

    def check(i, field, actual, expected):
        error = dist(actual, expected)
        if not isfinite(error):
            raise ValueError(f"steps[{i}].{field}: non-finite difference")
        if error > TOLERANCE_MM:
            differences.append(dict(step=i, field=field, expected=expected, actual=actual, errorMm=error))

    # The control mechanism pins local +X to Base +X. Only the roll remains unknown.
    # Fit it once, so later movement of the fixed block cannot redefine the basis.
    first = observations[0]
    fixed = reference["fixedInX1Mm"]
    check(0, "F1FromF0InBaseMm", _sub(first["F1"], first["F0"]), _sub(fixed["F1"], fixed["F0"]))
    dx, dy, dz = _sub(first["F3"], first["F0"])
    span = hypot(dy, dz)
    check(0, "F3FromF0InX1Mm", [dx, span, 0], _sub(fixed["F3"], fixed["F0"]))
    if differences:
        return result
    c, s = dy / span, dz / span

    def in_x1(delta):
        x, y, z = delta
        return [x, c*y + s*z, -s*y + c*z]

    for i, (points, target) in enumerate(zip(observations, reference["steps"], strict=True)):
        check(i, "r5FromF0InX1Mm", in_x1(_sub(points["R5"], points["F0"])), target["r5FromF0InX1Mm"])
        if not i:
            continue
        previous = observations[i - 1]
        for name in fixed:
            check(i, name + "DeltaInBaseMm", _sub(points[name], previous[name]), target["fixedDeltaInBaseMm"])
        delta = _sub(points["R5"], previous["R5"])
        if "r5DeltaInBaseMm" in target:
            check(i, "r5DeltaInBaseMm", delta, target["r5DeltaInBaseMm"])
        else:
            check(i, "r5DeltaInX1Mm", in_x1(delta), target["r5DeltaInX1Mm"])
            result["r5ChordMm"] = hypot(*delta)
    result["matches"] = not differences
    return result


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
    return 0 if report["matches"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
