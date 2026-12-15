"""Assemble the two 10 mm Swiss test cubes and audit their saved vertices at two static angles."""
import argparse
import json
from pathlib import Path

from osd_exchange_fixture import triangles
from swiss_cube_fixture import CORNERS, FACES, cube_osd
from swiss_cube_reference import check_corners
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_import_mcp import stdio_session
from verify_swiss_manual_b_mcp import FIXTURES, IDENTITY, check_matrix, multiply
from verify_swiss_osd_assembly import TEMPLATE, assemble_pair, check_fields, digest, read_artifact
from verify_swiss_osd_package import PARENTS, call, check_vector, require


def verify(server, installation, scratch):
    reference = json.loads((FIXTURES / "type-a-cubes.json").read_text(encoding="utf-8"))
    check_fields(dict(template=TEMPLATE, frame="X1", units="mm", edgeMm=10), reference, "cube fixture")
    config = reference["setup"]
    x, y, z = config["centerInX1Mm"]
    b_at_zero = [0, 0, 1, x, 0, 1, 0, y, -1, 0, 0, z, 0, 0, 0, 1]
    rotating = multiply(b_at_zero, reference["rotatingToB"])
    check_matrix(rotating, reference["rotatingToX1AtZero"], "neutral image")
    head = (cube_osd(reference["fixedToX1"]), cube_osd(rotating))
    assembly = assemble_pair(server, installation, scratch, head, config, IDENTITY,
                             node_images="all", spindles=True, check_axes=True)
    directory = Path(assembly["directory"])
    files = {row["path"]: row for row in assembly["inventory"]["files"]}
    images = {row["parentId"]: row for row in assembly["images"] + assembly["nodeImages"] + assembly["spindleImages"]}
    require(len(files) == 11 and len(images) == 10, "Incomplete Type A assembly")
    vertices = [CORNERS[index] for face in FACES for index in face]
    for key, pose in zip(PARENTS, ("fixedToX1", "rotatingToB"), strict=True):
        image = images[key]
        saved = read_artifact(directory / image["model"])
        require(triangles(saved) == vertices and image["snapCount"] == 8, f"{key}: changed cube geometry")
        check_matrix(split_pose(saved)[1], reference[pose], f"{key} stored Matrix")

    xml = Path(assembly["xmlPath"])
    require(b"CHFileName" not in read_artifact(xml), "Unexpected hull reference")
    poses = []
    with stdio_session(server, installation, scratch, scratch) as send:
        for angle, expected in zip((0, 90), reference["poses"], strict=True):
            compare(angle, expected["angleDeg"])
            audit = call(send, "audit_machine_files", path=str(xml), sourceSha256=files[xml.name]["sha256"],
                         requiredBodies=list(images), swissHeadDeg=angle)
            check_fields(dict(linkCount=10, complete=False, collisionsChecked=False, motionChecked=False,
                              shapeMatchChecked=False, uniqueBytes=sum(files[i["model"]]["size"] for i in images.values())),
                         audit, "audit")
            compare([dict(id=key, status="ch_required", linkCount=1) for key in images], audit["requiredBodies"])
            compare(sorted(images), sorted(link["parentId"] for link in audit["links"]))
            for link in audit["links"]:
                key = link["parentId"]
                image = images[key]
                require(link["referencesValid"] and link["ch"]["status"] == "unassigned", key)
                check_fields(dict(status="ok", sha256=image["sha256"], surfaceTriangles=12 if key in PARENTS else 4,
                                  byteCount=files[image["model"]]["size"]), link["osd"], key)
            placed = audit["swissHead"]
            check_fields(dict(frame="X1", units="mm", angleDeg=angle, initialDeg=0, designDeg=0,
                              effectiveDeg=angle, centerInX1Mm=[x, y, z]), placed, "head")
            bounds = check_corners(placed, angle)
            check_vector(bounds["signedAxisGapsMm"], expected["signedAxisGapsMm"], "intervals")
            poses.append(dict(angleDeg=angle, **bounds))
    for relative, row in files.items():
        require(digest(read_artifact(directory / relative)) == row["sha256"], f"Changed file {relative}")
    report = dict(frame="X1", units="mm", manifestSha256=assembly["manifestSha256"],
                  editorVersion=assembly["editorVersion"], xmlSha256=files[xml.name]["sha256"],
                  axisCount=assembly["axisComparison"]["actualCount"], imageCount=len(images), poses=poses,
                  chChecked=False, camVerified=False, motionChecked=False)
    for name, result in (("swiss-osd-assembly.json", assembly), ("cube-bounds.json", report)):
        with (scratch / name).open("x", encoding="utf-8") as file:
            json.dump(result, file, indent=2)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path)
    parser.add_argument("scratch", type=Path, help="New folder for source cubes, generated assembly and bounds")
    args = parser.parse_args()
    print(json.dumps(verify(args.server.resolve(strict=True), args.installation.resolve(strict=True),
                            args.scratch.resolve())))
