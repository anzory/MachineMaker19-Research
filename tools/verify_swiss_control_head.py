"""Cross-check a saved synthetic Type A head with paged MCP reads and an isolated OSDReader dump."""

import argparse
import json
from pathlib import Path

from swiss_control_cubes import COLORS, SIDE_NORMALS
from swiss_control_geometry import ANGLES, check_control_pose
from swiss_control_points import check_control_points
from swiss_cube_fixture import FACES
from swiss_cube_sat import _check_values
from verify_layout import compare
from verify_step_import_mcp import stdio_session
from verify_swiss_control_machine import HEAD
from verify_swiss_manual_b_mcp import FIXTURES
from verify_swiss_osd_assembly import artifact_directory, check_fields, digest, read_artifact
from verify_swiss_osd_package import call, require


def read_pages(send, path, pin, matrix):
    records = []
    for first in (0, 8):
        page = call(send, "inspect_osd_snaps", path=str(path), sourceSha256=pin,
                    placed=False, firstSnap=first, snapCount=8)
        check_fields(dict(schema="mm.osd-snaps/1", sourceSha256=pin, frame="osd-local", snapCount=16,
                          firstSnap=first, nextSnap=8 if first == 0 else None), page, path.name)
        _check_values(page["matrixRowMajor"], matrix, path.name)
        compare(8, len(page["records"]), f"{path.name} page size")
        records.extend(page["records"])
    return records


def check_mesh(mesh, pin, matrix, indices, records):
    compare(pin, mesh["sha256"])
    _check_values(mesh["matrixRowMajor"], matrix, "reader Matrix")
    for record, snap in zip(records, mesh["snaps"], strict=True):
        _check_values(snap["position"], record["geometry"]["position"], "reader point")
        _check_values(snap["normal"], record["readerNormal"], "reader Snap normal")
    compare(72, len(mesh["vertices"]))
    compare(72, len(mesh["normals"]))
    for cube, (color, group) in enumerate(zip(indices, mesh["groups"], strict=True)):
        _check_values(group["rgb"], COLORS[color], "reader RGB")
        start = 36 * cube
        forward = list(range(start, start + 36))
        # The reader returns the same vertices twice in the index list, reversing the second pass.
        compare(forward + forward[::-1], group["indices"], "two-sided indices")
        for face, triangle in enumerate(FACES):
            for corner, point in enumerate(triangle):
                i = start + 3 * face + corner
                _check_values(mesh["vertices"][i], mesh["snaps"][8 * cube + point]["position"], f"vertex {i}")
                _check_values(mesh["normals"][i], SIDE_NORMALS[face // 2], f"normal {i}")


def verify(server, root, reader, scratch):
    reference = json.loads((FIXTURES / "type-a-control.json").read_text(encoding="utf-8"))
    cubes = json.loads((FIXTURES / "type-a-cubes.json").read_text(encoding="utf-8"))
    assembly = json.loads(read_artifact(root / "swiss-osd-assembly.json"))
    compare(reference["manifestSha256"], assembly["manifestSha256"])
    directory = artifact_directory(assembly, root / "temp")
    arguments = assembly["auditArguments"]
    xml = Path(arguments["path"])
    require(xml.parent == directory and xml.suffix == ".xml", "Unexpected control XML")
    pins = {directory / item["path"]: item["sha256"] for item in reference["images"]}
    pins[xml] = arguments["sourceSha256"]
    for path, pin in pins.items():
        compare(pin, digest(read_artifact(path)), path.name)
    native = json.loads(read_artifact(reader))
    records, poses = {}, []
    scratch.mkdir()
    with stdio_session(server, scratch / "absent", scratch, scratch) as send:
        for branch, (axis, _, pose) in HEAD.items():
            path = directory / "Images" / f"{axis}.osd"
            local = records[branch] = read_pages(send, path, pins[path], cubes[pose])
            colors = (0, 2) if branch == "rotating" else (1, 3)
            check_mesh(native[axis], pins[path], cubes[pose], colors, local)
        audit = call(send, "audit_machine_files", **arguments,
                     swissHeadAnglesDeg=list(ANGLES), swissSnapLimit=16)
        compare(reference["imageComparison"], audit["imageComparison"])
        for angle, head in zip(ANGLES, audit["swissHeads"], strict=True):
            check_control_pose(head, angle, preview_limit=16)
            points = {branch: check_control_points(head, angle, branch, local)
                      for branch, local in records.items()}
            poses.append(dict(angleDeg=angle, cornersInX1Mm=points))
    for path, pin in pins.items():
        compare(pin, digest(read_artifact(path)), f"unchanged {path.name}")
    report = dict(manifestSha256=assembly["manifestSha256"], readerSha256=digest(read_artifact(reader)),
                  snapsPerBranch={key: len(rows) for key, rows in records.items()}, poses=poses)
    with (scratch / "head-checks.json").open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2)
    return dict(snaps=report["snapsPerBranch"], angles=ANGLES, cornersChecked=sum(map(len, records.values())) * len(poses))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serverDll", type=Path)
    parser.add_argument("savedControl", type=Path, help="Existing verify_swiss_control_machine.py output")
    parser.add_argument("readerJson", type=Path, help="Read-SwissControlHead.ps1 output")
    parser.add_argument("newScratch", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.serverDll.resolve(strict=True), args.savedControl.resolve(strict=True),
                            args.readerJson.resolve(strict=True), args.newScratch.resolve())))
