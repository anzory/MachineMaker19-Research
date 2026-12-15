"""Verify synthetic Swiss Pair drafts, their persisted geometry and EOF behavior over MCP."""
import argparse
import math
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID
import xml.etree.ElementTree as ET

from step_confirmation import digest
from step_pair import step_assembly
from swiss_pair_images import CASES as SAVED_CASES
from verify_base_points import saved_points
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_confirmation_mcp import confirm
from verify_step_fixed_pin import call
from verify_step_geometry_mcp import expected_geometry, inspect, inventory, unchanged
from verify_step_import_mcp import import_step, read_package, stdio_session
from verify_step_units import SCALES
from verify_swiss_local_reference import reference
from verify_swiss_manual_b_mcp import (
    CENTER, IDENTITY, check_matrix, multiply, rotate_about_center, setup,
)
from verify_swiss_pair_core import check_reverse, check_schema
from verify_swiss_placements_mcp import check_point, transform_point
from verify_swiss_step_images_mcp import TOOL as IMAGES, check_pair_edge
from verify_swiss_step_mcp import ASSEMBLY_TO_X1, verify_preview


TOOL = "create_swiss_step_draft"
PROFILE = "SWISS_DRAFT_PROFILE"
PARENTS = {"fixed": "AxisX1", "rotating": "AxisB"}
HOLDER_READBACK = {
    "socketNodeCount": 0,
    "toolBlockCount": 6,
    "x1Turn": {
        "number": 7,
        "axis": "X1",
        "block": "X1TurnBlockNode",
        "nodeType": "ToolHolderNode",
        "connection": "Fixed",
        "enabled": True,
    },
    "bTools1": {
        "number": 11,
        "axis": "B",
        "block": "BTools1BlockNode",
        "nodeType": "ToolHolderNode",
        "connection": "Fixed",
        "enabled": True,
    },
}
CASES = SAVED_CASES + (
    (30, 0), (0, 90), (90, 45), (12.5, 73.75), (0, 30), (45.25, 12.5),
    (0.001953125, 0), (89.984375, 0.0625), (89.9375, 0.0625), (0, 0.001953125),
)
LOSSY_ANGLES = ((0.1, 0), (0, 0.1), (12.345, 12.345), (30.12345, 0),
                (0.0009765625, 0), (0, 0.0009765625), (89.9990234375, 0), (12.25, 89.9990234375))
CUSTOM_SETUPS = (
    setup(45.25, 12.5, center=[-4.5, 6.25, -8.75], thickness=23.75),
    setup(45.25, 12.5, center=[0, 0, 0]),
    setup(30, 0, center=[-0.1, 0.2, 0.3], thickness=0.1),
)
LOSSY_DIMENSIONS = (
    setup(45.25, 12.5, center=[0.0009765625, CENTER[1], CENTER[2]]),
    setup(45.25, 12.5, thickness=0.0009765625),
    setup(45.25, 12.5, center=[CENTER[0], CENTER[1], 89.9990234375]),
    setup(45.25, 12.5, thickness=89.9990234375),
)
REFERENCE_EDGE_ANGLES = {0, 45, 90}


def check_rejections(send, root, request, receipt, source_model):
    confirmed = Path(request["path"])
    copied = copytree(confirmed.parent, root / "copied confirmation") / confirmed.name
    before = inventory(root)
    first, second = request["bindings"]
    value = request["setup"]
    frame = request["assemblyToX1"]
    for changes, error in (
        (dict(manifestSha256=receipt["manifestSha256"]), "STEP_MANIFEST_MISMATCH"),
        (dict(path=receipt["manifestPath"], manifestSha256=receipt["manifestSha256"]),
         "STEP_CONFIRMATION_REQUIRED"),
        (dict(path=str(copied)), "STEP_CONFIRMATION_REQUIRED"),
        (dict(setup=dict(value, designDeg=True)), "SWISS_B_FORMAT"),
        (dict(setup=dict(value, initialDeg=91)), "SWISS_B_RANGE"),
        (dict(assemblyToX1=dict(frame, frame="x1")), "POSE_FRAME"),
        (dict(assemblyToX1=dict(frame, matrixRowMajor=[0] * 16)), "POSE_MATRIX"),
        (dict(bindings=[dict(first, branch="Rotating"), second]), "SWISS_B_BRANCH"),
        (dict(bindings=[dict(first, nodeId="unrecognized-part"), second]), "POSE_SOURCE"),
        (dict(bindings=[first, dict(second, nodeId=first["nodeId"])]), "POSE_DUPLICATE"),
        (dict(bindings=[second]), "POSE_INCOMPLETE"),
        (dict(bindings=[first, dict(second, branch=first["branch"])]), PROFILE),
    ):
        call(send, TOOL, dict(request, **changes), error)
        unchanged(root, before)

    raw = source_model.read_bytes()
    source_model.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    try:
        tampered = inventory(root)
        call(send, TOOL, request, "OSD_DIGEST_MISMATCH")
        unchanged(root, tampered)
    finally:
        source_model.write_bytes(raw)
    unchanged(root, before)


def check_xml(xml, setup_value, editor_version, guid, seen, *, spindles=False, node_roles=()):
    effective, center = check_schema(xml, setup_value["initialDeg"], setup_value["designDeg"],
                                     seen, setup_value["centerInX1Mm"], spindles=spindles, node_roles=node_roles)
    machine, = ET.parse(xml).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    if UUID(machine.find("GUID").attrib["DefaultValue"]) != UUID(guid):
        raise ValueError(f"{xml}: XML GUID differs from the receipt")
    tags = machine.findall(".//*[@ID='MachineMakerVersion']")
    tag, = tags
    if tag is not machine.find("SCType[@ID='MachineMakerVersion']"):
        raise ValueError(f"{xml}: expected a direct editor version tag")
    for name, value in dict(Type="String", DefaultValue=editor_version, Enabled="False",
                            IsNightBuildVersion="False").items():
        if tag.get(name) != value:
            raise ValueError(f"{xml}: unexpected editor version attribute {name}")
    for group, number in (("LatheTools", "7"), ("AxialTools", "11")):
        tool = machine.find(f"MachineDimensions/{group}/Tool1")
        if tool.find("Enabled").get("DefaultValue") != "True" or tool.find("N").get("DefaultValue") != number:
            raise ValueError(f"{xml}: unexpected Tool1 in {group}")
    thickness = float(machine.find("MachineDimensions/AxialTools/Thickness").attrib["DefaultValue"])
    if thickness != setup_value["thicknessMm"]:
        raise ValueError(f"{xml}: unexpected axial thickness {thickness}")
    return effective, center


def check_image(row, path, branch, occurrence, source, expected_pose, to_x1, setup_value, reverse):
    saved = path.read_bytes()
    metadata = dict(row)
    check_matrix(metadata.pop("localMatrixRowMajor"), expected_pose, f"{path} reported matrix")
    parent = PARENTS[branch]
    compare(dict(nodeId=occurrence["nodeId"], branch=branch, parentId=parent,
                 model=f"Images/{parent}.osd", sourceOsdSha256=digest(source),
                 sha256=digest(saved)), metadata)
    source_body, _, source_offset = split_pose(source)
    body, pose, offset = split_pose(saved)
    if source_offset is None or offset != source_offset or body != source_body:
        raise ValueError(f"{path}: bytes outside the matrix payload changed")
    check_matrix(pose, expected_pose, f"{path} stored matrix")

    source_points = saved_points(source, [])
    output_points = saved_points(saved, [])
    by_vertex = dict(zip(source_points, output_points, strict=True))
    expected_points = {tuple(p) for p in occurrence["points"]}
    if by_vertex.keys() != expected_points:
        raise ValueError(f"{path}: saved point set does not match the STEP occurrence")
    rotating = branch == "rotating"
    effective = setup_value["initialDeg"] - setup_value["designDeg"]
    cx, cy, cz = setup_value["centerInX1Mm"]
    theta = math.radians(effective)
    cosine, sine = math.cos(theta), math.sin(theta)
    for point, local in zip(source_points, output_points, strict=True):
        x, y, z = transform_point(ASSEMBLY_TO_X1, point)
        wanted_local = (cz - z, y - cy, x - cx) if rotating else (x, y, z)
        check_point(local, wanted_local, f"{path} local point")
        if rotating:
            dy, dz = y - cy, z - cz
            y, z = cy + cosine * dy - sine * dz, cz + sine * dy + cosine * dz
        check_point(transform_point(to_x1, local), (x, y, z), f"{path} point in X1")
    reference_edge = setup_value["centerInX1Mm"] == CENTER and effective in REFERENCE_EDGE_ANGLES
    if not reverse and setup_value == setup(45.25, 12.5):
        # Independent check by @anzory in Research PR 1, issuecomment-7705088084.
        vertex = (-14, 9, 44) if rotating else (11, 22, 33)
        expected = (-0.5, -51.3942384611, 67.3046746774) if rotating else (-13.5, -6.25, 65.75)
        check_point(transform_point(to_x1, by_vertex[vertex]), expected, f"{path} at +32.75 degrees")
    if not reverse and setup_value == CUSTOM_SETUPS[0]:
        # Independent shifted-center check by @anzory, issuecomment-7705607289.
        vertex = (-14, 9, 44) if rotating else (11, 22, 33)
        expected = (-0.5, -71.5422802881, 42.8722929322) if rotating else (-13.5, -6.25, 65.75)
        if rotating:
            check_point(by_vertex[vertex], (-85.5, -37.5, 4), f"{path} shifted AxisB")
        check_point(transform_point(to_x1, by_vertex[vertex]), expected, f"{path} shifted center")
    if reverse and (not rotating or reference_edge):
        check_reverse(parent, by_vertex, to_x1, effective)
    elif not reverse and rotating and reference_edge:
        check_pair_edge(source, saved, to_x1, effective)
    return saved


def check_draft(send, root, scratch, request, geometry, models, parents, rotating, seen, reverse, version):
    files_before, paths_before = inventory(root)
    result = call(send, TOOL, request)
    rows = result.pop("images")
    listed = result.pop("inventory")
    directory = Path(result["directory"])
    if (not directory.is_absolute() or directory == scratch or not directory.is_relative_to(scratch)
            or directory.resolve(strict=True) != directory or not directory.is_dir()
            or directory.relative_to(root) in paths_before):
        raise ValueError(f"Unexpected draft directory: {directory}")
    xml = Path(result["xmlPath"])
    editor_version, guid = result["editorVersion"], result["guid"]
    if editor_version != {"19": "19.0.0.5", "20": "20.0.1.7"}[version]:
        raise ValueError(f"Unexpected editor version on {version}")
    if (xml.parent != directory or xml.suffix != ".xml" or xml.resolve(strict=True) != xml
            or not xml.is_file() or not isinstance(editor_version, str) or not editor_version.strip()):
        raise ValueError(f"Unexpected XML path or editor version: {xml}, {editor_version!r}")
    compare(dict(schema="mm.swiss-draft/1", template="Type A (X2 - Y)", units="mm",
                 sourceSha256=geometry["sourceSha256"], manifestSha256=request["manifestSha256"],
                 directory=str(directory), temporary=True, id=xml.stem, guid=guid,
                 xmlPath=str(xml), editorVersion=editor_version, editorVersionStatus="written",
                 restoredBlockEnabled=dict(x1Turn=False, bTools1=False), holderReadback=HOLDER_READBACK,
                 editorVerified=False, camVerified=False, motionChecked=False, chChecked=False), result)
    value = request["setup"]
    effective, center = check_xml(xml, value, editor_version, guid, seen)
    neutral_parent = list(parents[0, 0])
    neutral_parent[3:12:4] = center
    rotating_parent = multiply(rotate_about_center(effective, center), neutral_parent)
    angles = value["initialDeg"], value["designDeg"]
    if center == CENTER and angles in parents:
        check_matrix(rotating_parent, parents[angles], f"{xml} AxisB in X1")

    # At zero effective B, the saved Type A frame maps X1 offsets to (-Z, Y, X).
    cx, cy, cz = value["centerInX1Mm"]
    rotating_local = [
        0, 0, -1, cz - 32.75,
        1, 0, 0, -17.25 - cy,
        0, -1, 0, 8.5 - cx,
        0, 0, 0, 1,
    ]
    if value["centerInX1Mm"] == CENTER:
        check_matrix(rotating_local, rotating, f"{xml} reference AxisB-local matrix")

    branches = {binding["nodeId"]: binding["branch"] for binding in request["bindings"]}
    if not isinstance(rows, list) or len(rows) != len(branches):
        raise ValueError("Unexpected draft image rows")
    by_id = {row["nodeId"]: row for row in rows}
    if list(by_id) != [item["nodeId"] for item in geometry["occurrences"]]:
        raise ValueError("Unexpected draft image rows")
    files = {xml.name: xml.read_bytes()}
    for occurrence in geometry["occurrences"]:
        node_id = occurrence["nodeId"]
        branch = branches[node_id]
        fixed = branch == "fixed"
        model = f"Images/{PARENTS[branch]}.osd"
        path = directory / model
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Expected a regular OSD: {path}")
        files[model] = check_image(by_id[node_id], path, branch, occurrence, models[occurrence["model"]],
                                   ASSEMBLY_TO_X1 if fixed else rotating_local,
                                   IDENTITY if fixed else rotating_parent, value, reverse)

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
    return written, new_paths


def check_other_packages(send, root, work, scratch, request, allocated, version):
    for unit, nested in (("mm", True), ("cm", False)):
        order = "CD" if nested else "Pair"
        raw = step_assembly(unit, nested=nested)
        path = work / f"{order}-{unit}.step"
        path.write_bytes(raw)
        receipt = import_step(send, path, digest(raw))
        original, manifest, models = read_package(receipt, scratch, raw, version, order)
        allocated.add(original.parent)
        geometry = expected_geometry(receipt, manifest, models, version, order, SCALES[unit])
        inspect(send, dict(path=str(original), manifestSha256=receipt["manifestSha256"]), geometry)
        confirmed, pin = confirm(send, receipt, snapshot(original.parent), scratch, allocated)
        bindings = [dict(nodeId=item["nodeId"], branch=("fixed", "rotating")[index % 2])
                    for index, item in enumerate(geometry["occurrences"])]
        args = dict(request, path=str(confirmed), manifestSha256=pin, bindings=bindings)
        before = inventory(root)
        verify_preview(send, args, geometry, path.name)
        call(send, TOOL, args, PROFILE)
        unchanged(root, before)


def verify(server, version, root, reverse):
    release = f"Version {version}"
    installation = Path(os.environ["ProgramData"]) / "Sprut Technology/SprutCAM" / release / "MachineMaker"
    cam = Path(os.environ["ProgramFiles"]) / f"Sprut Technology/SprutCAM {version}/Bin64/sc.exe"
    work, scratch = (root / name for name in ("STEP inputs", "server temp"))
    for path in (work, scratch):
        path.mkdir()
    raw = step_assembly("mm")
    source = work / "Pair-mm.step"
    source.write_bytes(raw)
    parents, rotating = reference(version)

    expected_files, expected_paths, seen = {}, set(), set()
    with patch.dict(os.environ, MM_CAM_EXE=str(cam)), stdio_session(server, installation, work, scratch) as send:
        schemas = {tool["name"]: tool["inputSchema"] for tool in send("tools/list", {})["tools"]}
        keys = {"path", "manifestSha256", "setup", "assemblyToX1", "bindings"}
        if set(schemas[TOOL]["required"]) != keys or set(schemas[TOOL]["properties"]) != keys:
            raise ValueError("Unexpected draft tool arguments")
        compare(schemas[IMAGES]["properties"], schemas[TOOL]["properties"])

        receipt = import_step(send, source, digest(raw))
        original, manifest, models = read_package(receipt, scratch, raw, version, "Pair")
        geometry = expected_geometry(receipt, manifest, models, version, "Pair", SCALES["mm"])
        inspect(send, dict(path=str(original), manifestSha256=receipt["manifestSha256"]), geometry)
        allocated = {original.parent}
        confirmed, pin = confirm(send, receipt, snapshot(original.parent), scratch, allocated)
        order = ("rotating", "fixed") if reverse else ("fixed", "rotating")
        bindings = [dict(nodeId=occurrence["nodeId"], branch=branch)
                    for occurrence, branch in zip(geometry["occurrences"], order, strict=True)]
        request = dict(path=str(confirmed), manifestSha256=pin, setup=setup(0, 0), bindings=bindings[::-1],
                       assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1))
        check_rejections(send, root, request, receipt, confirmed.parent / geometry["occurrences"][0]["model"])
        before = inventory(root)
        for angle, design in LOSSY_ANGLES:
            args = dict(request, setup=setup(angle, design))
            verify_preview(send, args, geometry, f"preview only {angle}/{design}")
            call(send, TOOL, args, "SWISS_ANGLE_PRECISION")
            unchanged(root, before)
        for value in LOSSY_DIMENSIONS:
            args = dict(request, setup=value)
            verify_preview(send, args, geometry, f"preview only dimensions {value}")
            unchanged(root, before)
            call(send, TOOL, args, "SWISS_DIMENSION_PRECISION")
            unchanged(root, before)
        if not reverse:
            check_other_packages(send, root, work, scratch, request, allocated, version)

        standard_setups = tuple(setup(angle, design) for angle, design in CASES)
        for value in standard_setups + CUSTOM_SETUPS:
            args = dict(request, setup=value)
            verify_preview(send, args, geometry, str(value))
            files, paths = check_draft(send, root, scratch, args, geometry, models, parents, rotating, seen, reverse, version)
            expected_files.update(files)
            expected_paths.update(paths)
        inputs = inventory(work)

    if any(folder.exists() for folder in allocated):
        raise ValueError("A STEP package survived EOF")
    paths_in_scratch = {(root / path).relative_to(scratch) for path in expected_paths} - {Path(".")}
    files_in_scratch = {path.relative_to(scratch).as_posix(): checksum
                        for path, checksum in expected_files.items()}
    unchanged(scratch, (files_in_scratch, paths_in_scratch))
    unchanged(work, inputs)
    print(version, "reversed" if reverse else "normal", len(seen), "Swiss drafts survived EOF unchanged")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=["19", "20"])
    args = parser.parse_args()
    for reverse in (False, True):
        with TemporaryDirectory(prefix="mm-swiss-draft-") as temp:
            verify(args.server.resolve(strict=True), args.version, Path(temp).resolve(), reverse)
