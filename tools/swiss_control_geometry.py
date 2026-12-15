"""Verify the synthetic two-cube branches of a Type A Swiss head audit."""

from math import cos, radians, sin, sqrt

from swiss_cube_fixture import CORNERS
from swiss_cube_sat import TOLERANCE_MM, _check_values, _project


ANGLES = (0, 45.25, 52, 90)
CENTER = (12.5, -25.25, 37.75)
X1_AXES = ((1, 0, 0), (0, 1, 0), (0, 0, 1))


def _branch(head, name, matrix, position, shift, preview_limit):
    _check_values(head[f"{name}ToX1"], matrix, f"{name}ToX1")
    first = [position(*corner) for corner in CORNERS]
    second = [(x + shift, y, z) for x, y, z in first]
    snaps = head[f"{name}Snaps"]
    preview = snaps["snapPreview"]
    expected_preview = (first + second)[:preview_limit]
    has_more = len(expected_preview) < len(first) + len(second)
    if snaps["snapCount"] != 16 or snaps["hasMoreSnaps"] is not has_more or len(preview) != len(expected_preview):
        raise ValueError(f"{name}: expected {len(expected_preview)} preview points out of sixteen snaps")
    for index, (record, point) in enumerate(zip(preview, expected_preview, strict=True)):
        if record["index"] != index or record["kind"] != "point":
            raise ValueError(f"{name} snap {index}: expected an ordered point")
        _check_values(record["geometry"]["position"], point, f"{name} snap {index}")

    intervals = [_project(first + second, axis) for axis in X1_AXES]
    bounds = [list(side) for side in zip(*intervals, strict=True)]
    lower, upper = head[f"{name}BoundsMm"]
    _check_values(lower, bounds[0], f"{name} lower bounds")
    _check_values(upper, bounds[1], f"{name} upper bounds")
    return first, second, bounds


def _gap(fixed, rotating, axis):
    fixed_min, fixed_max = _project(fixed, axis)
    rotating_min, rotating_max = _project(rotating, axis)
    forward = rotating_min - fixed_max
    backward = fixed_min - rotating_max
    sign = 1 if forward > backward else -1
    return max(forward, backward), [sign * component for component in axis]


def check_control_pose(head, angle, *, preview_limit=8):
    """Check one audit head and return a compact JSON-safe geometry summary."""
    if angle not in ANGLES:
        raise ValueError(f"Unsupported control angle: {angle}")
    if head["frame"] != "X1" or head["units"] != "mm":
        raise ValueError("Expected the Swiss head in X1 millimeters")
    for field, value in (("initialDeg", 45.25), ("designDeg", 0), ("angleDeg", angle),
                         ("effectiveDeg", angle)):
        _check_values([head[field]], [value], field)
    _check_values(head["centerInX1Mm"], CENTER, "centerInX1Mm")

    c, s = cos(radians(angle)), sin(radians(angle))
    cx, cy, cz = CENTER
    fixed_matrix = (1, 0, 0, cx, 0, 1, 0, cy - 5, 0, 0, 1, cz + 15, 0, 0, 0, 1)
    rotating_matrix = (
        1, 0, 0, cx, 0, c, -s, cy + 14 * c + 5 * s,
        0, s, c, cz + 14 * s - 5 * c, 0, 0, 0, 1,
    )

    def fixed_position(x, y, z):
        return cx + x, cy - 5 + y, cz + 15 + z

    def rotating_position(x, y, z):
        dy, dz = 14 + y, z - 5
        return cx + x, cy + c * dy - s * dz, cz + s * dy + c * dz

    fixed, fixed_second, fixed_bounds = _branch(head, "fixed", fixed_matrix, fixed_position, -30, preview_limit)
    rotating, rotating_second, rotating_bounds = _branch(
        head, "rotating", rotating_matrix, rotating_position, 40, preview_limit
    )
    axes = (*X1_AXES, (0, c, s), (0, -s, c))
    projections = [_gap(fixed + fixed_second, rotating + rotating_second, axis) for axis in axes]
    gap, normal = max(projections, key=lambda projection: projection[0])
    separation = head["surfaceSeparation"]
    if angle == 90:
        expected = dict(status="inconclusive", gapMm=None, normalInX1=None)
        if gap >= -TOLERANCE_MM or separation != expected:
            raise ValueError(f"Expected inconclusive branch projection at {angle:g} degrees")
    else:
        if gap <= TOLERANCE_MM or separation["status"] != "separated":
            raise ValueError(f"Expected separated branch projections at {angle:g} degrees")
        _check_values([separation["gapMm"]], [gap], "surfaceSeparation.gapMm")
        _check_values(separation["normalInX1"], normal, "surfaceSeparation.normalInX1")

    summary = dict(angleDeg=angle, fixedBoundsMm=fixed_bounds, rotatingBoundsMm=rotating_bounds,
                   surfaceSeparation=separation)
    if angle in (0, 90):
        gaps = [_gap(fixed, rotating, axis)[0] for axis in X1_AXES]
        _check_values(gaps, (-10, 9, 10) if angle == 0 else (-10, -10, -9), "First pair axis gaps")
        other_pairs = ((fixed, rotating_second), (fixed_second, rotating), (fixed_second, rotating_second))
        if any(_gap(a, b, X1_AXES[0])[0] <= TOLERANCE_MM for a, b in other_pairs):
            raise ValueError("Expected the other cube pairs to have disjoint X intervals")
        summary["signedAxisGapsMm"] = gaps
        # Both cubes are axis-aligned at these two poses.
        if angle == 0:
            summary["firstPairDistanceMm"] = sqrt(sum(max(0, extent) ** 2 for extent in gaps))
        else:
            summary["firstPairIntersectionMm"] = [-extent for extent in gaps]
    return summary
