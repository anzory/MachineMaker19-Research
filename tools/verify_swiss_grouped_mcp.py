"""Verify synthetic Twin grouped Swiss drafts and their persisted OSD vertices over MCP."""

import argparse
import os
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scan_osd import V2_SIZES
from step_confirmation import digest
from step_pair import step_assembly
from verify_base_points import saved_points
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_confirmation_mcp import confirm
from verify_step_fixed_pin import call
from verify_step_geometry_mcp import expected_geometry, inspect, inventory, unchanged
from verify_step_import_mcp import VERSIONS, import_step, read_package, stdio_session
from verify_step_nested import identify
from verify_step_units import SCALES
from verify_swiss_draft_mcp import HOLDER_READBACK, PARENTS, PROFILE, TOOL as PAIR, check_xml
from verify_swiss_local_reference import reference
from verify_swiss_manual_b_mcp import IDENTITY, check_matrix, multiply, rotate_about_center, setup
from verify_swiss_placements_mcp import check_point, transform_point
from verify_swiss_step_mcp import ASSEMBLY_TO_X1, verify_preview


TOOL = "create_swiss_grouped_draft"
CASES = ((0, 0), (45.25, 12.5), (90, 0))
EDITOR_VERSIONS = {"19": "19.0.0.5", "20": "20.0.1.7"}


def sections(data):
    """Split at the two ShadeWireMode records, never at matching payload bytes."""
    split_pose(data)
    modes = []
    offset = 105
    while offset < len(data):
        if data[offset] == 5:
            modes.append(offset)
        offset += 1 + V2_SIZES[data[offset]]
    shade, wire = modes
    if shade != 299 or data[105] != 6 or data[170] != 7 or data[shade+1] != 1 or data[wire+1] != 0:
        raise ValueError("Unexpected grouped OSD layout")
    return data[shade+2:wire], data[wire+2:]


def check_sections(raw, sources, native=False):
    first, second = sources
    a, b = [struct.unpack_from("<6d", source, 106) for source in sources]
    wanted = tuple((min if i < 3 else max)(x, y) for i, (x, y) in enumerate(zip(a, b, strict=True)))
    if struct.unpack_from("<6d", raw, 106) != wanted:
        raise ValueError("Grouped Box differs from the component union")
    for saved, left, right in zip(sections(raw), sections(first), sections(second), strict=True):
        expected = left + right
        if not native:
            if saved != expected:
                raise ValueError("Grouped primitive records changed")
            continue
        # Native rotations can change the sign of a zero component in normals.
        if len(saved) != len(expected):
            raise ValueError("Changed native section length")
        pos = 0
        while pos < len(expected):
            end = pos + 1 + V2_SIZES[expected[pos]]
            if saved[pos:end] != expected[pos:end] and not (
                    expected[pos] == saved[pos] == 2 and
                    struct.unpack_from("<3f", saved, pos+1) == struct.unpack_from("<3f", expected, pos+1)):
                raise ValueError(f"Native merge changed record at {pos}")
            pos = end


# Independent controls by @anzory in Research PR 1, issuecomment-7705967045.
PEER = {
    "fixed": {
        (111, -28, 58): ((36.5, 93.75, 90.75), (36.5, 93.75, 90.75)),
        (-69, 87, 37): ((-78.5, -86.25, 69.75), (-78.5, -86.25, 69.75)),
    },
    "rotating": {
        (86, -41, 69): ((-64, 94, 37), (49.5, 19.1853010511, 142.4280971383)),
        (-94, 76, 24): ((-19, -86, -80), (-67.5, -107.8578700709, 7.2059367087)),
    },
}


def check_vertices(path, raw, sources, local_matrix, parent, x1_matrix, controls):
    _, saved_matrix, _ = split_pose(raw)
    check_matrix(saved_matrix, local_matrix, f"{path} stored local matrix")
    check_sections(raw, sources)
    # Exact source record order first, then compare the effect of the reloaded matrix.
    vertices = [saved_points(data, []) for data in sources]
    n = 12 if len(sources[0]) == 536 else 24
    ordered = vertices[0][:n] + vertices[1][:n] + vertices[0][n:] + vertices[1][n:]
    pending = dict(controls)
    for point, saved in zip(ordered, saved_points(raw, []), strict=True):
        check_point(saved, transform_point(local_matrix, point), f"{path} local vertex")
        check_point(transform_point(parent, saved), transform_point(x1_matrix, point), f"{path} X1 vertex")
        if point in pending:
            local, x1 = pending.pop(point)
            check_point(saved, local, f"{path} independent local control")
            check_point(transform_point(parent, saved), x1, f"{path} independent X1 control")
    if pending:
        raise ValueError(f"{path}: missing independent controls {pending}")


def check_draft(send, root, scratch, request, geometry, models, parents, rotating, seen, version, peer):
    files_before, paths_before = inventory(root)
    result = call(send, TOOL, request)
    images, listed = result.pop("images"), result.pop("inventory")
    directory = Path(result["directory"])
    if (not directory.is_absolute() or directory == scratch or not directory.is_relative_to(scratch)
            or directory.resolve(strict=True) != directory or not directory.is_dir()
            or directory.relative_to(root) in paths_before):
        raise ValueError(f"Unexpected grouped draft directory: {directory}")
    xml = Path(result["xmlPath"])
    if (xml.parent != directory or xml.suffix != ".xml" or xml.resolve(strict=True) != xml
            or not xml.is_file()):
        raise ValueError(f"Unexpected grouped draft XML path: {xml}")
    editor_version, guid = EDITOR_VERSIONS[version], result["guid"]
    compare(dict(schema="mm.swiss-grouped-draft/1", template="Type A (X2 - Y)", units="mm",
                 sourceSha256=geometry["sourceSha256"], manifestSha256=request["manifestSha256"],
                 directory=str(directory), temporary=True, id=xml.stem, guid=guid,
                 xmlPath=str(xml), editorVersion=editor_version, editorVersionStatus="written",
                 restoredBlockEnabled=dict(x1Turn=False, bTools1=False), holderReadback=HOLDER_READBACK,
                 editorVerified=False, camVerified=False, motionChecked=False, chChecked=False), result)
    value = request["setup"]
    effective, center = check_xml(xml, value, editor_version, guid, seen)
    swing = rotate_about_center(effective, center)
    axis_b = multiply(swing, parents[0, 0])
    angles = value["initialDeg"], value["designDeg"]
    if angles in parents:
        check_matrix(axis_b, parents[angles], f"{xml} AxisB in X1")

    files = {xml.name: xml.read_bytes()}
    image_names = {branch: f"Images/{parent}.osd" for branch, parent in PARENTS.items()}
    for name in image_names.values():
        path = directory / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Expected a regular grouped OSD: {path}")
        files[name] = path.read_bytes()

    branches = {binding["nodeId"]: binding["branch"] for binding in request["bindings"]}
    sources = {branch: [] for branch in PARENTS}
    checksums = []
    if not isinstance(images, list):
        raise ValueError("Expected grouped image records")
    for row, occurrence in zip(images, geometry["occurrences"], strict=True):
        node_id = occurrence["nodeId"]
        branch = branches[node_id]
        name = image_names[branch]
        metadata = dict(row)
        check_matrix(metadata.pop("localMatrixRowMajor"),
                     ASSEMBLY_TO_X1 if branch == "fixed" else rotating, f"{node_id} local matrix")
        compare(dict(nodeId=node_id, branch=branch, parentId=PARENTS[branch],
                     model=name, sourceOsdSha256=occurrence["sha256"], sha256=digest(files[name])), metadata)
        checksums.append(metadata["sourceOsdSha256"])
        sources[branch].append(models[occurrence["model"]])
    if len(set(checksums)) != 4 or len({digest(files[name]) for name in image_names.values()}) != 2:
        raise ValueError("Expected four distinct sources and two distinct grouped images")

    for branch, local, parent, x1 in (
        ("fixed", ASSEMBLY_TO_X1, IDENTITY, ASSEMBLY_TO_X1),
        ("rotating", rotating, axis_b, multiply(swing, ASSEMBLY_TO_X1)),
    ):
        name = image_names[branch]
        check_vertices(directory / name, files[name], sources[branch], local, parent, x1, peer.get(branch, {}))

    compare(dict(schema="mm.swiss-files/1", files=[
        dict(path=name, size=len(files[name]), sha256=digest(files[name])) for name in sorted(files)
    ]), listed)
    written = {directory / name: digest(raw) for name, raw in files.items()}
    new_files = {path.relative_to(root).as_posix(): checksum for path, checksum in written.items()}
    new_paths = {path.relative_to(root) for path in written} | {
        parent.relative_to(root) for path in written for parent in path.parents
        if parent.is_relative_to(scratch)
    }
    unchanged(root, (files_before | new_files, paths_before | new_paths))
    return written, new_paths, {branch: files[name] for branch, name in image_names.items()}


def check_profiles(send, root, request, occurrences, receipt):
    before = inventory(root)
    for fixed_count in (0, 1, 3, 4):
        bindings = [dict(nodeId=item["nodeId"], branch="fixed" if index < fixed_count else "rotating")
                    for index, item in enumerate(occurrences)]
        call(send, TOOL, dict(request, bindings=bindings), PROFILE)
        unchanged(root, before)

    bindings = [dict(nodeId=item["nodeId"], branch="fixed" if index % 2 == 0 else "rotating")
                for index, item in enumerate(occurrences)]
    valid = dict(request, bindings=bindings)
    for changes, error in (
        (dict(manifestSha256=receipt["manifestSha256"]), "STEP_MANIFEST_MISMATCH"),
        (dict(path=receipt["manifestPath"], manifestSha256=receipt["manifestSha256"]),
         "STEP_CONFIRMATION_REQUIRED"),
        (dict(bindings=bindings[:-1]), "POSE_INCOMPLETE"),
        (dict(bindings=bindings[:-1] + [bindings[0]]), "POSE_DUPLICATE"),
        (dict(setup=setup(0.1, 0)), "SWISS_ANGLE_PRECISION"),
        (dict(setup=setup(45, 0, thickness=0.0009765625)), "SWISS_DIMENSION_PRECISION"),
    ):
        call(send, TOOL, dict(valid, **changes), error)
        unchanged(root, before)
    source = Path(request["path"]).parent / occurrences[-1]["model"]
    data = source.read_bytes()
    try:
        source.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        changed = inventory(root)
        call(send, TOOL, valid, "OSD_DIGEST_MISMATCH")
        unchanged(root, changed)
    finally:
        source.write_bytes(data)
    unchanged(root, before)


def verify(server, version, root):
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    cam = Path(os.environ["ProgramFiles"]) / f"Sprut Technology/SprutCAM {version}/Bin64/sc.exe"
    work, scratch = (root / name for name in ("STEP inputs", "server temp"))
    for folder in (work, scratch):
        folder.mkdir()
    sources = {}
    for order in ("CD", "DC"):
        raw = step_assembly("mm", nested=True, reverse_root=order == "DC")
        source = work / f"Twin-{order}-mm.step"
        source.write_bytes(raw)
        sources[order] = source, raw
    inputs = inventory(work)
    parents, rotating = reference(version)

    allocated, seen, expected_files, expected_paths = set(), set(), {}, set()
    with patch.dict(os.environ, MM_CAM_EXE=str(cam)), stdio_session(server, installation, work, scratch) as send:
        schemas = {tool["name"]: tool["inputSchema"] for tool in send("tools/list", {})["tools"]}
        keys = {"path", "manifestSha256", "setup", "assemblyToX1", "bindings"}
        schema = schemas[TOOL]
        if set(schema["required"]) != keys or set(schema["properties"]) != keys:
            raise ValueError("Unexpected grouped draft tool arguments")
        compare(schemas[PAIR]["properties"], schema["properties"])

        for order, (source, raw) in sources.items():
            receipt = import_step(send, source, digest(raw))
            original, manifest, models = read_package(receipt, scratch, raw, version, order)
            allocated.add(original.parent)
            scale = SCALES["mm"]
            geometry = expected_geometry(receipt, manifest, models, version, order, scale)
            inspect(send, dict(path=str(original), manifestSha256=receipt["manifestSha256"]), geometry)
            confirmed, pin = confirm(send, receipt, snapshot(original.parent), scratch, allocated)
            request = dict(path=str(confirmed), manifestSha256=pin, setup=setup(45.25, 12.5),
                           assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1))
            occurrences = geometry["occurrences"]
            check_profiles(send, root, request, occurrences, receipt)
            labels = [identify(models[item["model"]], scale)[0] for item in occurrences]
            if labels != [outer + inner for outer in order for inner in "AB"]:
                raise ValueError(f"{order}: unexpected manifest order {labels}")
            for fixed_labels in ({"CA", "DA"}, {"CA", "CB"}):
                bindings = [dict(nodeId=item["nodeId"], branch="fixed" if label in fixed_labels else "rotating")
                            for item, label in zip(occurrences, labels, strict=True)]
                baseline = None
                for angles in CASES:
                    args = dict(request, setup=setup(*angles), bindings=bindings[::-1])
                    verify_preview(send, args, geometry, f"{order} {angles}")
                    files, paths, images = check_draft(
                        send, root, scratch, args, geometry, models, parents, rotating, seen, version,
                        PEER if fixed_labels == {"CA", "DA"} and angles == (45.25, 12.5) else {}
                    )
                    if baseline is not None and images != baseline:
                        raise ValueError(f"{order}: grouped OSD bytes changed with the setup angle")
                    baseline = images
                    expected_files.update(files)
                    expected_paths.update(paths)

    if any(folder.exists() for folder in allocated):
        raise ValueError("A STEP package survived EOF")
    paths_in_scratch = {(root / path).relative_to(scratch) for path in expected_paths} - {Path(".")}
    files_in_scratch = {path.relative_to(scratch).as_posix(): checksum
                        for path, checksum in expected_files.items()}
    unchanged(scratch, (files_in_scratch, paths_in_scratch))
    unchanged(work, inputs)
    print(version, len(seen), "grouped Swiss drafts verified for CD/DC and preserved after EOF")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=VERSIONS)
    options = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-grouped-") as temp:
        verify(options.server.resolve(strict=True), options.version, Path(temp).resolve())
