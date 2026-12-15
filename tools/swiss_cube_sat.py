"""Check static contact between the two Swiss fixture cubes in X1."""

from math import cos, isclose, radians, sin

from swiss_cube_fixture import CORNERS


TOLERANCE_MM = 1e-8


def _check_values(actual, expected, label):
    if not isinstance(actual, (list, tuple)) or len(actual) != len(expected):
        raise ValueError(f"{label}: expected {len(expected)} values")
    for index, (value, wanted) in enumerate(zip(actual, expected, strict=True)):
        if type(value) not in (int, float) or not isclose(value, wanted, rel_tol=0, abs_tol=TOLERANCE_MM):
            raise ValueError(f"{label}[{index}]: expected {wanted}, received {value!r}")


def _check_branch(head, branch, expected_matrix, expected_position):
    matrix_field = f"{branch}ToX1"
    matrix = head[matrix_field]
    _check_values(matrix, expected_matrix, matrix_field)
    snaps = head[f"{branch}Snaps"]
    preview = snaps["snapPreview"]
    if (snaps["snapCount"] != 8 or snaps["hasMoreSnaps"] is not False
            or not isinstance(preview, list) or len(preview) != 8):
        raise ValueError(f"{branch}: expected exactly eight corner snaps")

    positions = []
    for index, (record, corner) in enumerate(zip(preview, CORNERS, strict=True)):
        label = f"{branch}Snap[{index}]"
        if record["index"] != index or record["kind"] != "point":
            raise ValueError(f"{label}: expected an ordered point snap")
        position = record["geometry"]["position"]
        _check_values(position, expected_position(*corner), label)
        x, y, z = corner
        transformed = tuple(
            matrix[i] * x + matrix[i + 1] * y + matrix[i + 2] * z + matrix[i + 3]
            for i in (0, 4, 8)
        )
        _check_values(position, transformed, f"{label} through {matrix_field}")
        positions.append(position)

    axes = tuple(zip(*positions, strict=True))
    lower, upper = head[f"{branch}BoundsMm"]
    _check_values(lower, tuple(map(min, axes)), f"{branch}BoundsMm[0]")
    _check_values(upper, tuple(map(max, axes)), f"{branch}BoundsMm[1]")
    return positions


def _project(positions, axis):
    values = [sum(value * component for value, component in zip(point, axis, strict=True))
              for point in positions]
    return min(values), max(values)


def check_contact(head, angle):
    """Verify fixture snapshots and classify contact by five separating axes."""
    c, s = cos(radians(angle)), sin(radians(angle))
    fixed_matrix = (1, 0, 0, 12.5, 0, 1, 0, -30.25, 0, 0, 1, 52.75, 0, 0, 0, 1)
    rotating_matrix = (
        1, 0, 0, 12.5,
        0, c, -s, -25.25 + 14 * c + 5 * s,
        0, s, c, 37.75 + 14 * s - 5 * c,
        0, 0, 0, 1,
    )

    def fixed_position(x, y, z):
        return 12.5 + x, -30.25 + y, 52.75 + z

    def rotating_position(x, y, z):
        dy, dz = 14 + y, z - 5
        return 12.5 + x, -25.25 + c * dy - s * dz, 37.75 + s * dy + c * dz

    fixed = _check_branch(head, "fixed", fixed_matrix, fixed_position)
    rotating = _check_branch(head, "rotating", rotating_matrix, rotating_position)
    axes = ((1, 0, 0), (0, 1, 0), (0, 0, 1), (0, c, s), (0, -s, c))
    gaps = []
    for axis in axes:
        fixed_min, fixed_max = _project(fixed, axis)
        rotating_min, rotating_max = _project(rotating, axis)
        gaps.append(max(fixed_min - rotating_max, rotating_min - fixed_max))

    # Relative to the pivot, the fixed and rotating centers are (0, 20)
    # and (19*c, 19*s) in YZ. Each axis measures a center gap minus both radii.
    radius_sum = 5 * (1 + abs(c) + abs(s))
    expected_gaps = (-10, abs(19 * c) - radius_sum, abs(19 * s - 20) - radius_sum,
                     abs(19 - 20 * s) - radius_sum, abs(20 * c) - radius_sum)
    _check_values(gaps, expected_gaps, "SAT gaps in mm")

    gap = max(gaps)
    classification = "touching"
    if gap > TOLERANCE_MM:
        classification = "separated"
    elif gap < -TOLERANCE_MM:
        classification = "overlap"
    return dict(signedAxisGapsMm=gaps[:3], satGapMm=gap, classification=classification)
