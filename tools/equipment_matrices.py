"""Verify the sampled MM-10 matrix chain and report output positions."""

import math
from numbers import Real


_TOLERANCE = 1e-5
_IDENTITY = (
    1, 0, 0, 0,
    0, 1, 0, 0,
    0, 0, 1, 0,
    0, 0, 0, 1,
)
_TRANSFORM_DATA = (
    1, 0, 0, -40,
    0, 1, 0, -410,
    0, 0, 1, -567,
    0, 0, 0, 1,
)


def _close(actual, expected):
    return all(
        math.isclose(value, target, rel_tol=0.0, abs_tol=_TOLERANCE)
        for value, target in zip(actual, expected)
    )


def _rigid_matrix(name, values):
    try:
        matrix = tuple(values)
    except TypeError as error:
        raise ValueError(f"{name} must contain 16 real numbers") from error
    if len(matrix) != 16 or any(
        isinstance(value, bool) or not isinstance(value, Real) for value in matrix
    ):
        raise ValueError(f"{name} must contain 16 real numbers")
    try:
        matrix = tuple(map(float, matrix))
    except OverflowError as error:
        raise ValueError(f"{name} must contain finite values") from error
    if not all(map(math.isfinite, matrix)):
        raise ValueError(f"{name} must contain finite values")
    if not _close(matrix[12:16], (0, 0, 0, 1)):
        raise ValueError(f"{name} has an invalid homogeneous row")

    # Axis drive scale does not change the handedness of the static frame.
    column_products = tuple(
        sum(matrix[4 * row + i] * matrix[4 * row + j] for row in range(3))
        for i in range(3)
        for j in range(3)
    )
    if not _close(column_products, (1, 0, 0, 0, 1, 0, 0, 0, 1)):
        raise ValueError(f"{name} has a non-orthogonal linear part")
    a, b, c, _, d, e, f, _, g, h, i = matrix[:11]
    if a * (e*i - f*h) - b * (d*i - f*g) + c * (d*h - e*g) <= 0:
        raise ValueError(f"{name} has a reflected frame")
    return matrix


def _multiply(left, right):
    return tuple(
        sum(left[4 * row + k] * right[4 * k + col] for k in range(4))
        for row in range(4)
        for col in range(4)
    )


def _positions(output, seat, point):
    world = tuple(
        output[4 * row + 3]
        + sum(output[4 * row + col] * point[col] for col in range(3))
        for row in range(3)
    )
    seat_offset = tuple(world[row] - seat[4 * row + 3] for row in range(3))
    # The inverse of an orthogonal linear part is its transpose.
    relative = tuple(
        sum(seat[4 * row + col] * seat_offset[row] for row in range(3))
        for col in range(3)
    )
    if not all(map(math.isfinite, world + relative)):
        raise ValueError("Output position exceeds the finite numeric range")
    return {"world": world, "seat": relative}


def check_matrices(
    seat_world, base_local, base_world, axis_local, axis_world, output_local, output_world
) -> dict:
    """Validate flat row-major matrices for column vectors with abs tolerance 1e-5.

    Raise ValueError for invalid matrices or inconsistent links. Return
    base_local_classification, point, and origin. Each position maps world and
    seat to an (x, y, z) tuple.
    """
    seat_world = _rigid_matrix("seat_world", seat_world)
    base_local = _rigid_matrix("base_local", base_local)
    base_world = _rigid_matrix("base_world", base_world)
    axis_local = _rigid_matrix("axis_local", axis_local)
    axis_world = _rigid_matrix("axis_world", axis_world)
    output_local = _rigid_matrix("output_local", output_local)
    output_world = _rigid_matrix("output_world", output_world)

    for actual, parent, local, equation in (
        (base_world, seat_world, base_local, "base_world = seat_world · base_local"),
        (axis_world, base_world, axis_local, "axis_world = base_world · axis_local"),
        (output_world, axis_world, output_local, "output_world = axis_world · output_local"),
    ):
        if not _close(actual, _multiply(parent, local)):
            raise ValueError(f"Inconsistent matrix chain: {equation}")

    if _close(base_local, _IDENTITY):
        classification = "identity"
    elif _close(base_local, _TRANSFORM_DATA):
        classification = "transformData"
    else:
        classification = "other"

    return {
        "base_local_classification": classification,
        "point": _positions(output_world, seat_world, (10, 30, 40)),
        "origin": _positions(output_world, seat_world, (0, 0, 0)),
    }
