"""Check mixed triangular and quadrilateral STEP faces through the static MCP tools."""
import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from step_quad_box import BOX, box_sources, expected_boxes

from verify_step_facet_images_mcp import check_images, create
from verify_step_facet_layout_mcp import verify_layout
from verify_step_facet_package_mcp import CREATE, MANIFEST, call, check_package, digest, occurrence_ids
from verify_step_facets_mcp import inspect
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_source_mcp import unique_fields

SOURCE = Path(__file__).resolve().parents[1] / "contracts/layout/prism-pair.step"
PIN = "a8d4851596ac5172abc268a09ee9ba90fda2a34ccaf4a5605a6280d5f0fd11c5"


def expected_prisms():
    # Coordinates calculated independently from the two placements, in root mm.
    first = [(11, 22, 33), (16, 22, 33), (11, 29, 33), (11, 22, 44), (16, 22, 44), (11, 29, 44)]
    second = [(-14, 9, 44), (-14, 14, 44), (-21, 9, 44), (-14, 9, 55), (-14, 14, 55), (-21, 9, 55)]
    faces = [(43, [32, 34, 33]), (48, [35, 36, 37]),
             (54, [32, 33, 36]), (54, [32, 36, 35]),
             (60, [33, 34, 37]), (60, [33, 37, 36]),
             (66, [34, 32, 35]), (66, [34, 35, 37])]
    parts = []
    for path, vertices in ((71, first), (76, second)):
        triangles = [dict(faceId=face, pointIds=ids, points=[vertices[key - 32] for key in ids])
                     for face, ids in faces]
        parts.append(dict(path=[path], definitionId=16, solidId=68, triangles=triangles))
    return parts


def bad_prisms(raw):
    anchor = b"#32,#33,#36,#35"
    if raw.count(anchor) != 1:
        raise ValueError("Unexpected prism loop")
    for label, sequence, error in (
        ("crossed", b"#32,#36,#33,#35", "PLANE"),
        ("reversed", b"#32,#35,#36,#33", "PLANE"),
        ("duplicate", b"#32,#33,#36,#32", "LINK"),
        ("nonplanar", b"#32,#33,#36,#37", "PLANE"),
        ("five", b"#32,#33,#36,#35,#37", "FORMAT"),
    ):
        yield label, raw.replace(anchor, sequence), "STEP_FACET_" + error
    # The first diagonal alone would accept both of these invalid loops.
    for name, point, code in (("concave", b"2.,2.,6.", "PLANE"), ("collinear", b"3.5,2.,8.5", "DEGENERATE")):
        edited = raw.replace(anchor, b"#32,#33,#81,#35")
        yield name, edited.replace(b"#49=", b"#81=CARTESIAN_POINT('',(" + point + b"));\n#49="), "STEP_FACET_" + code


def verify(server, root, version, name, raw, pin, parts, invalid):
    if digest(raw) != pin:
        raise ValueError(f"Unexpected {name} source hash")
    work, scratch = root / "source", root / "output"
    work.mkdir(parents=True)
    scratch.mkdir()
    # inspect_machine_layout uses the installed OSD reader on the generated images only.
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    with stdio_session(server, installation, work, scratch) as send:
        for label, bad, error in invalid:
            path = work / f"{label}.step"
            path.write_bytes(bad)
            before = set(root.rglob("*"))
            args = dict(path=str(path), sourceSha256=digest(bad))
            inspect(send, path, digest(bad), None, None, error)
            create(send, args, error)
            call(send, CREATE, args, error)
            if set(root.rglob("*")) != before or path.read_bytes() != bad:
                raise ValueError(f"{label}: rejection changed files")

        path = work / f"{name}.step"
        path.write_bytes(raw)
        args = dict(path=str(path), sourceSha256=pin)
        inspect(send, path, pin, 1, parts, None)
        images = check_images(create(send, args), scratch, pin, 1, parts)
        report = call(send, CREATE, args)
        folder, files = check_package(report, scratch, pin, 1, 12, occurrence_ids(parts), parts)
        manifest = files.pop(MANIFEST)
        bundle = folder / MANIFEST, manifest, json.loads(manifest, object_pairs_hook=unique_fields), files
        verify_layout(send, bundle, [("Z", False), ("X", False)], reverse=True)
        verify_layout(send, bundle, [("X", False), ("X", True)])
        verify_layout(send, bundle, [("Z", False), ("X", False)], pin_override=pin,
                      error="LAYOUT_MANIFEST_MISMATCH")
        print(version, name, "package", len(manifest), digest(manifest))
        for name, data in files.items():
            print(name, len(data), digest(data))
    if (path.read_bytes() != raw or images.exists() or folder.exists()
            or any(item.is_file() for item in scratch.rglob("*"))):
        raise ValueError("Source changed or temporary output left after EOF")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    args = parser.parse_args()
    server = args.server.resolve(strict=True)
    prism = SOURCE.read_bytes()
    box, crossed = box_sources()
    with TemporaryDirectory(prefix="mm-quad-") as directory:
        for selected in VERSIONS:
            root = Path(directory).resolve() / selected
            verify(server, root / "prism", selected, "prism", prism, PIN, expected_prisms(), bad_prisms(prism))
            verify(server, root / "box", selected, "box", box, BOX, expected_boxes(),
                   [("crossed", crossed, "STEP_FACET_PLANE")])
    print("16 prism and 24 box triangles, 4 layouts and 8 invalid loops verified per installation")
