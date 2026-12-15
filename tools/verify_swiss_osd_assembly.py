"""Verify a Swiss OSD assembly over MCP stdio and retain its receipt."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

from osd_exchange_fixture import fixture as exchange_fixture
from swiss_joint_reference import check_joint_result, joint_spec
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_import_mcp import stdio_session
from verify_swiss_draft_mcp import HOLDER_READBACK, check_xml
from verify_swiss_manual_b_mcp import check_matrix, check_number
from verify_swiss_osd_draft import check_kinematic_chains
from verify_swiss_osd_images import TOOL as IMAGES
from verify_swiss_osd_package import ASSEMBLY_TO_X1, BRANCHES, PARENTS, call, fixture, require, setup
from verify_swiss_pair_core import NODE_IMAGE_PATHS
from verify_swiss_spindles import posed_fixture, replace_matrix


ASSEMBLE = "assemble_swiss_osd_package"
CONTROL_MANIFEST = "2307f7ff420a7622164a48dac3d5c30d8f9ff786e06e589b083f01e374c27932"
TEMPLATE = "Type A (X2 - Y)"
AXIS_SPEC = Path(__file__).resolve().parents[1] / "contracts" / "swiss" / "type-a-expected-axes.json"
ASSEMBLY_FLAGS = dict(temporary=True, machineCoreVerified=False, camVerified=False,
                      motionChecked=False, chChecked=False, editorVerified=False)
NODE_IMAGE_POSES = {
    "Base": (-4.25, 16.5, 28.125),
    "X2": (41.5, -12.25, 6.75),
    "Y1": (7.375, 53.25, -19.5),
    "Y2": (-22.75, -9.625, 44.25),
    "Z1": (31.125, -42.75, 12.5),
    "Z2": (-56.625, 24.5, -17.25),
}


def digest(content):
    return sha256(content).hexdigest()


def check_fields(expected, actual, label):
    compare(expected, {key: actual[key] for key in expected}, label)


def image_schema_paths(chains):
    paths = {}
    for chain in chains.values():
        path = []
        for node in chain:
            if node["role"] == "Base":
                parent = "Schema"
            elif node["axis"] is not None:
                parent = "Axis" + node["axis"]
            else:
                break
            path = [*path, parent]
            compare(paths.setdefault(parent, path), path, f"Consistent prefix for {parent}")
    return paths


def check_comparison(audit, differences, label, count=10):
    compare(dict(matches=not differences, expectedCount=count, matchedCount=count - len(differences),
                 differences=differences), audit["imageComparison"], label)


def expected_handoff(assembly):
    """Derive pins from a synthetic receipt. File and XML verification are separate checks."""
    paths = image_schema_paths(assembly["skeleton"]["kinematicChains"])
    hashes = {item["path"]: item["sha256"] for item in assembly["inventory"]["files"]}
    required, images = [], []
    for row in assembly["images"] + assembly.get("spindleImages", []) + assembly.get("nodeImages", []):
        parent = row["parentId"]
        path = paths.get(parent)
        require(path is not None or parent == "AxisY2", f"No chain for {parent}")
        images.append(dict(parentId=parent, sha256=hashes[row["model"]], schemaPath=path,
                           schemaIndex=0 if path else None))
        if row["status"] == "ok":
            required.append(parent)
    return dict(path=assembly["xmlPath"], sourceSha256=hashes[assembly["id"] + ".xml"],
                requiredBodies=required, expectedImages=images) if required else None


def check_handoff(send, assembly, *, legacy=False):
    expected = expected_handoff(assembly)
    arguments = expected if legacy and "auditArguments" not in assembly else assembly["auditArguments"]
    compare(expected, arguments, "Assembly audit arguments")
    if arguments is None:
        return None
    audit = call(send, "audit_machine_files", **arguments)
    check_comparison(audit, [], "Assembly image pins", len(expected["expectedImages"]))
    required = expected["requiredBodies"]
    compare([dict(id=parent, status="ch_required", linkCount=1) for parent in required],
            audit["requiredBodies"], "Suggested bodies")
    compare(False, audit["complete"], "OSD-only audit")
    return audit


def artifact_directory(result, scratch):
    directory = Path(result["directory"])
    require(directory != scratch and directory.is_relative_to(scratch) and directory.is_dir()
            and directory.resolve(strict=True) == directory, f"Unexpected output directory {directory}")
    return directory


def read_artifact(path):
    require(path.is_file() and path.resolve(strict=True) == path, f"Unexpected artifact path {path}")
    return path.read_bytes()


def check_axis_comparison(result, matches, label, count=8):
    check_fields(ASSEMBLY_FLAGS, result, label)
    comparison = result["axisComparison"]
    compare(dict(matches=matches, actualCount=count, expectedCount=count, missingFromSpec=[], missingFromSkeleton=[]),
            {key: value for key, value in comparison.items() if key != "differences"}, label)
    differences = comparison["differences"]
    if matches:
        compare([], differences, label)
        return

    parent, direction, y2 = sorted(differences, key=lambda row: row["role"])
    compare(dict(role="Y2", field="directionInBaseAtHome", expected=[-1, 0, 0], actual=[1, 0, 0]), y2, label)
    compare(dict(role="B", field="parentRole", expected="Y1", actual="X1"), parent, label)
    compare(dict(role="C2", field="directionInBaseAtHome"),
            {key: value for key, value in direction.items() if key not in ("expected", "actual")}, label)
    for key, wanted in (("expected", [0, 0, 1]), ("actual", [0, 0, -1])):
        vector = direction[key]
        require(isinstance(vector, list) and len(vector) == 3, f"{label}: invalid {key} direction")
        for index, (value, component) in enumerate(zip(vector, wanted, strict=True)):
            check_number(value, component, f"{label}.{key}[{index}]")


def check_local_images(result, key, directory, files, sources, role_key, frame, empty_role=None):
    if not sources:
        require(key not in result, f"Unexpected {key} without requested images")
        return
    rows = result[key]
    require(isinstance(rows, list), f"Expected a {key} array")
    for row, (path, source) in zip(rows, sorted(sources.items(), key=lambda item: item[0].stem), strict=True):
        role = path.stem
        parent = NODE_IMAGE_PATHS[role][0] if role_key == "role" else f"Axis{role}"
        model = "Base" if role == "Base" else parent
        relative = f"Images/{model}.osd"
        saved = files[relative] = read_artifact(directory / relative)
        require(saved == source, f"{relative}: differs from source OSD")
        _, pose, offset = split_pose(source)
        require(offset is not None, f"{relative}: missing source Matrix")
        metadata = dict(row)
        check_matrix(metadata.pop("localMatrixRowMajor"), pose, f"{relative} reported pose")
        empty = role == empty_role
        compare({role_key: role, "parentId": parent, "model": relative, "frame": frame, "units": "mm",
                 "sourceSha256": digest(source), "sha256": digest(saved),
                 "status": "EMPTY_AXIS" if empty else "ok", "snapCount": 0 if empty else 3},
                metadata, relative)


def verify(server, installation, scratch, empty_x1=False, check_axes=False, spindles=False, empty_c2=False,
           *, node_images=None, check_joints=False):
    rotating = bytearray(exchange_fixture())
    _, _, offset = split_pose(rotating)
    require(offset is not None, "Missing source Matrix")
    # Apply (7.5, 2.75, -9.5) mm to the stored translation column.
    struct.pack_into("<3d", rotating, offset + 12 * 8, 27.5, -27.25, 40.5)
    fixed = fixture()[:299] if empty_x1 else fixture()
    return assemble_pair(server, installation, scratch, (fixed, bytes(rotating)),
                         setup(45.25, 12.5, center=[12.5, -25.25, 37.75]), ASSEMBLY_TO_X1,
                         empty_x1=empty_x1, spindles=spindles, empty_c2=empty_c2, node_images=node_images,
                         check_axes=check_axes or check_joints, check_variants=not check_joints,
                         check_joints=check_joints)


def assemble_pair(server, installation, scratch, head_images, setup_value, assembly_to_x1, *,
                  empty_x1=False, spindles=False, empty_c2=False, node_images=None,
                  check_axes=False, check_variants=False, check_joints=False):
    """Create one synthetic package. Only the original regression also requests comparison variants."""
    spindles = spindles or empty_c2
    scratch.mkdir()
    sources = {}
    for branch, content in zip(BRANCHES, head_images, strict=True):
        source = scratch / f"{branch}.osd"
        source.write_bytes(content)
        sources[source] = content
    items = [dict(path=str(path), sourceSha256=digest(content)) for path, content in sources.items()]
    if empty_x1:
        items[0]["allowEmptyAxis"] = True
    spindle_sources = {}
    if spindles:
        spindle_sources = {
            scratch / "C1.osd": replace_matrix(fixture(), 14.25, -6.5, 37.75),
            scratch / "C2.osd": replace_matrix(posed_fixture()[:299] if empty_c2 else posed_fixture(),
                                               -21.5, 8.25, 48.5),
        }
    node_sources = {}
    if node_images:
        node_roles = sorted(NODE_IMAGE_POSES) if node_images == "all" else ("Base", "Z2")
        node_sources = {
            scratch / f"{role}.osd": replace_matrix(fixture(), *NODE_IMAGE_POSES[role])
            for role in node_roles
        }
    for path, content in (spindle_sources | node_sources).items():
        path.write_bytes(content)
    with stdio_session(server, installation, scratch, scratch) as send:
        package = call(send, "create_osd_package", units="mm", items=items)
        manifest = Path(package["manifestPath"]).resolve(strict=True)
        require(manifest.is_relative_to(scratch), "Manifest outside scratch")
        raw_manifest = manifest.read_bytes()
        pin = digest(raw_manifest)
        compare(pin, package["manifestSha256"])
        require(pin != CONTROL_MANIFEST, "Expected a new manifest")
        document = json.loads(raw_manifest)
        check_fields(dict(schema="mm.assembly/1", units="mm", diagnostics=[]), document, "manifest")
        nodes = [node for node in document["nodes"] if node["model"] is not None]
        compare(["/Items/0", "/Items/1"], [node["id"] for node in nodes])
        compare(["part-0001.osd", "part-0002.osd"], [node["model"] for node in nodes])
        models = {}
        for node, model, content in zip(nodes, document["models"], sources.values(), strict=True):
            check_fields(dict(path=node["model"], sha256=digest(content)), model, "manifest model")
            path = manifest.parent / node["model"]
            require(read_artifact(path) == content, f"Wrong source OSD bytes in {path}")
            models[path] = content
        bindings = [dict(nodeId=node["id"], branch=branch)
                    for node, branch in zip(nodes, BRANCHES, strict=True)]
        request = dict(path=str(manifest), manifestSha256=pin, setup=setup_value, bindings=bindings[::-1],
                       assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=assembly_to_x1))
        reference = call(send, IMAGES, **request)
        if check_variants:
            refused = send("tools/call", dict(name="create_swiss_osd_draft", arguments=request))
            require(refused.get("isError") and "SWISS_DRAFT_PROFILE" in refused["content"][0]["text"],
                    "The direct native tool accepted an unpinned package")
        if node_sources:
            request["nodeImages"] = [
                dict(role=path.stem, path=str(path.resolve(strict=True)), sourceSha256=digest(content),
                     frame="node-local", units="mm")
                for path, content in reversed(node_sources.items())
            ]
        if spindles:
            request["spindleImages"] = [
                dict(axis=path.stem, path=str(path.resolve(strict=True)), sourceSha256=digest(content),
                     frame="axis-local", units="mm")
                for path, content in reversed(spindle_sources.items())
            ]
            if empty_c2:
                refused = send("tools/call", dict(name=ASSEMBLE, arguments=request))
                require(refused.get("isError") and "OSD_PACKAGE_EMPTY_AXIS" in refused["content"][0]["text"],
                        "Empty spindle accepted without allowEmptyAxis")
                request["spindleImages"][0]["allowEmptyAxis"] = True
        if check_axes:
            expected_axes = json.loads(AXIS_SPEC.read_text(encoding="utf-8"))[::-1]
            if check_variants:
                legacy = call(send, ASSEMBLE, **request, expectedAxes=expected_axes)
                check_axis_comparison(legacy, True, "four paths")
                require("y2" not in legacy["skeleton"]["kinematicChains"], "Y2 leaked into legacy paths")
            expected_axes.append(dict(role="Y2", parentRole="Base", axis="Y2", connection="Linear",
                                      directionInBaseAtHome=[1, 0, 0], units="mm", min=0, max=1000,
                                      limitsEnabled=True, control="Continues"))
            if check_joints:
                angles = (setup_value["initialDeg"], setup_value["designDeg"])
                expected_axes = joint_spec(expected_axes, *angles)
            result = call(send, ASSEMBLE, **request, expectedAxes=expected_axes)
            check_axis_comparison(result, True, "matching axes", 9)
            if check_joints:
                check_joint_result(result, *angles)
                wrong = joint_spec(expected_axes, *angles, mismatch=True)
                mismatch = call(send, ASSEMBLE, **request, expectedAxes=wrong)
                check_fields(ASSEMBLY_FLAGS, mismatch, "joint mismatch")
                check_joint_result(mismatch, *angles, mismatch=True)
            if check_variants:
                incorrect_fields = {"B": dict(parentRole="Y1"), "C2": dict(directionInBaseAtHome=[0, 0, 1]),
                                    "Y2": dict(directionInBaseAtHome=[-1, 0, 0])}
                incorrect_axes = [dict(axis, **incorrect_fields.get(axis["role"], {})) for axis in expected_axes]
                mismatch = call(send, ASSEMBLE, **request, expectedAxes=incorrect_axes)
                check_axis_comparison(mismatch, False, "mismatched axes", 9)
        else:
            result = call(send, ASSEMBLE, **request)
            require("axisComparison" not in result, "Unexpected comparison without expectedAxes")

    reference_dir = artifact_directory(reference, scratch)
    require("auditArguments" not in reference, "Image-only result unexpectedly offers an XML audit")
    directory = artifact_directory(result, scratch)
    require(not list(scratch.glob("MachineMakerDraft-*")), "Unexpected retained control workspace")
    require(not directory.is_relative_to(reference_dir) and not reference_dir.is_relative_to(directory)
            and not manifest.is_relative_to(directory), "Assembly directory overlaps an input or reference")
    check_fields(dict(schema="mm.swiss-osd-images/1", template=TEMPLATE, manifestSha256=pin),
                 reference, "reference")
    check_fields(dict(schema="mm.swiss-osd-assembly/1", template=TEMPLATE, manifestSha256=pin,
                      **ASSEMBLY_FLAGS), result, "assembly")

    xml = Path(result["xmlPath"])
    require(xml.parent == directory and xml.suffix == ".xml" and xml.stem == result["id"],
            f"Unexpected assembly XML path {xml}")
    xml_bytes = read_artifact(xml)
    version = result["editorVersion"]
    require(version in ("19.0.0.5", "20.0.1.7"), f"Unexpected editor version {version}")
    skeleton = result["skeleton"]
    check_fields(dict(machineCoreVerified=True, manifestSha256=CONTROL_MANIFEST,
                      xmlSha256=digest(xml_bytes), holderReadback=HOLDER_READBACK), skeleton, "skeleton")
    check_xml(xml, setup_value, version, result["guid"], set(), spindles=spindles,
              node_roles=[path.stem for path in node_sources])
    check_kinematic_chains(xml_bytes, skeleton["kinematicChains"], include_y2=check_axes)

    files = {xml.name: xml_bytes}
    for row, expected, node, source, branch, parent in zip(
        result["images"], reference["images"], nodes, models.values(), BRANCHES, PARENTS, strict=True
    ):
        model = f"{parent}.osd"
        relative = f"Images/{model}"
        baseline = read_artifact(reference_dir / model)
        saved = files[relative] = read_artifact(directory / relative)
        require(saved == baseline, f"{relative}: differs from independently written image")
        status = "METADATA_ONLY" if empty_x1 and branch == "fixed" else "ok"
        check_fields(dict(nodeId=node["id"], branch=branch, parentId=parent, model=model,
                          sourceModel=node["model"], sourceOsdSha256=digest(source),
                          sha256=digest(saved), status=status), expected, model)
        compare(dict(expected, model=relative), row, relative)
        source_body, _, source_offset = split_pose(source)
        body, pose, saved_offset = split_pose(saved)
        require(source_offset is not None and saved_offset == source_offset and body == source_body,
                f"{relative}: changed bytes outside Matrix")
        check_matrix(pose, row["localMatrixRowMajor"], f"{relative} stored pose")

    check_local_images(result, "spindleImages", directory, files, spindle_sources, "axis", "axis-local",
                       empty_role="C2" if empty_c2 else None)
    check_local_images(result, "nodeImages", directory, files, node_sources, "role", "node-local")

    compare(dict(schema="mm.swiss-files/1", files=[
        dict(path=name, size=len(files[name]), sha256=digest(files[name])) for name in sorted(files)
    ]), result["inventory"])
    for path, content in {**sources, **spindle_sources, **node_sources, **models, manifest: raw_manifest}.items():
        require(path.read_bytes() == content, f"Changed input {path}")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="Path to MachineMakerMcp.dll")
    parser.add_argument("installation", type=Path, help="Path to the MachineMaker installation")
    parser.add_argument("scratch", type=Path, help="New directory for package, assembly, and receipt")
    parser.add_argument("--empty-x1", action="store_true", help="Keep a metadata-only OSD on AxisX1")
    parser.add_argument("--audit", action="store_true", help="Pass the returned auditArguments to a fresh MCP session")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check-axes", action="store_true", help="Compare matching and mismatched axis specifications")
    checks.add_argument("--check-joints", action="store_true", help="Compare nine axes and vary five joint settings")
    parser.add_argument("--spindles", action="store_true", help="Verify explicit axis-local images for C1 and C2")
    parser.add_argument("--empty-c2", action="store_true", help="Use spindle images with a metadata-only C2")
    parser.add_argument("--node-images", choices=("all", "partial"),
                        help="Verify node-local images for all six additional roles or only Base and Z2")
    args = parser.parse_args()
    scratch = args.scratch.resolve()
    result = verify(args.server.resolve(strict=True), args.installation.resolve(strict=True), scratch,
                    empty_x1=args.empty_x1, check_axes=args.check_axes, spindles=args.spindles,
                    empty_c2=args.empty_c2, node_images=args.node_images, check_joints=args.check_joints)
    if args.audit:
        with stdio_session(args.server.resolve(strict=True), scratch, scratch, scratch) as send:
            check_handoff(send, result)
    receipt = scratch / "swiss-osd-assembly.json"
    receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(receipt)
