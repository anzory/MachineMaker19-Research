"""Verify the eight cube corners in the X1 frame at the two control poses."""
from swiss_cube_fixture import CORNERS
from verify_swiss_manual_b_mcp import check_matrix
from verify_swiss_osd_package import check_vector, require
from verify_swiss_placements_mcp import transform_point


def check_corners(head, angle):
    require(angle in (0, 90), f"Unsupported control angle: {angle}")
    expected_matrices = {
        "fixed": [1, 0, 0, 12.5, 0, 1, 0, -30.25, 0, 0, 1, 52.75, 0, 0, 0, 1],
        "rotating": (
            [1, 0, 0, 12.5, 0, 1, 0, -11.25, 0, 0, 1, 32.75, 0, 0, 0, 1]
            if angle == 0 else
            [1, 0, 0, 12.5, 0, 0, -1, -20.25, 0, 1, 0, 51.75, 0, 0, 0, 1]
        ),
    }
    bounds = {}
    for branch in ("fixed", "rotating"):
        matrix_field = f"{branch}ToX1"
        matrix = head[matrix_field]
        check_matrix(matrix, expected_matrices[branch], matrix_field)
        snaps = head[f"{branch}Snaps"]
        preview = snaps["snapPreview"]
        require(snaps["snapCount"] == 8 and snaps["hasMoreSnaps"] is False
                and isinstance(preview, list) and len(preview) == 8,
                f"{branch}: expected exactly eight corner snaps")
        positions = []
        for index, (record, corner) in enumerate(zip(preview, CORNERS, strict=True)):
            label = f"{branch}Snap[{index}]"
            require(record["index"] == index and record["kind"] == "point",
                    f"{label}: expected an ordered point snap")
            x, y, z = corner
            if branch == "fixed":
                expected = (12.5 + x, -30.25 + y, 52.75 + z)
            else:
                # The neutral B basis maps the local B point (5-z, 14+y, x)
                # to pivot-relative offsets (x, 14+y, z-5).
                dy, dz = 14 + y, z - 5
                if angle == 90:
                    dy, dz = -dz, dy
                expected = (12.5 + x, -25.25 + dy, 37.75 + dz)
            position = record["geometry"]["position"]
            check_vector(position, expected, label)
            check_vector(position, transform_point(matrix, corner), f"{label} through {matrix_field}")
            positions.append(position)
        axes = tuple(zip(*positions, strict=True))
        bounds[branch] = [[min(axis) for axis in axes], [max(axis) for axis in axes]]
        check_vector([max(axis) - min(axis) for axis in axes], (10, 10, 10), f"{branch} dimensions in mm")

    fixed_min, fixed_max = bounds["fixed"]
    rotating_min, rotating_max = bounds["rotating"]
    gaps = [
        max(f_min, r_min) - min(f_max, r_max)
        for f_min, f_max, r_min, r_max in zip(fixed_min, fixed_max, rotating_min, rotating_max, strict=True)
    ]
    check_vector(gaps, (-10, 9, 10) if angle == 0 else (-10, -10, -9), "Signed axis gaps in mm")
    return dict(fixedBoundsMm=bounds["fixed"], rotatingBoundsMm=bounds["rotating"], signedAxisGapsMm=gaps)
