"""Verify the ten Type A image placements after static XML reload at Home."""

from verify_layout import compare
from verify_swiss_manual_b_mcp import CENTER, IDENTITY, check_matrix, rotate_about_center
from verify_swiss_osd_assembly import NODE_IMAGE_POSES
from verify_swiss_osd_package import require
from verify_swiss_placements_mcp import check_point, transform_point


JOINTS = {
    "Base": (None, "Unset"),
    "X1": ("Y1", "Linear"),
    "B": ("X1", "Rotary"),
    "C1": ("Z1", "Rotary"),
    "C2": ("Z2", "Rotary"),
    "X2": ("Base", "Linear"),
    "Y1": ("Base", "Linear"),
    "Y2": ("Base", "Linear"),
    "Z1": ("Base", "Linear"),
    "Z2": ("X2", "Linear"),
}
SAMPLE = (1, 2, 3)


def check_home(report, result):
    images = report["images"]
    require(images.keys() == JOINTS.keys(), "Unexpected roles in Home readback")
    saved = {
        row[key].removeprefix(prefix): row
        for group, key, prefix in (
            ("images", "parentId", "Axis"),
            ("spindleImages", "axis", ""),
            ("nodeImages", "role", ""),
        )
        for row in result[group]
    }
    require(saved.keys() == JOINTS.keys()
            and sum(len(result[group]) for group in ("images", "spindleImages", "nodeImages")) == len(saved),
            "Unexpected or duplicate image roles in assembly receipt")

    x, y, z = SAMPLE
    translations = dict(NODE_IMAGE_POSES, C1=(14.25, -6.5, 37.75), C2=(-21.5, 8.25, 48.5))
    expected_points = {
        role: (tx - x, ty - y, tz + z) for role, (tx, ty, tz) in translations.items()
    }
    expected_points["X1"] = (37.5, 0.75, 85.75)
    rotation = rotate_about_center(45.25 - 12.5, CENTER)
    expected_points["B"] = transform_point(rotation, (34.75, 8.25, 76.25))

    for role, (parent, connection) in JOINTS.items():
        image, receipt = images[role], saved[role]
        compare(parent, image["parentRole"], f"{role}.parentRole")
        compare(connection, image["connection"], f"{role}.connection")
        compare(receipt["sha256"], image["sha256"], f"{role}.sha256")
        compare(12, image["vertices"], f"{role}.vertices")
        snaps = 1 if role == "B" else 3
        compare(snaps, image["snaps"], f"{role}.snaps")
        compare(snaps, receipt["snapCount"], f"{role} receipt snapCount")

        local = image["localMatrixRowMajor"]
        world = image["nodeWorldRowMajor"]
        check_matrix(local, receipt["localMatrixRowMajor"], f"{role}.localMatrixRowMajor")
        check_matrix(image["visualAfterXmlLoad"], IDENTITY, f"{role}.visualAfterXmlLoad")
        if role == "B":
            check_matrix(world, report["frames"]["axisB"], "B world matrix at Home")
        else:
            check_matrix(image["nodeLocalRowMajor"], IDENTITY, f"{role}.nodeLocalRowMajor")
            check_matrix(world, IDENTITY, f"{role}.nodeWorldRowMajor")

        point = transform_point(world, transform_point(local, SAMPLE))
        check_point(point, expected_points[role], f"{role} sample in world at Home")
        image["sampleInWorldMm"] = list(point)
