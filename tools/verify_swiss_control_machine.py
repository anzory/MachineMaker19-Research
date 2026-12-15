"""Build one synthetic Swiss Type A and audit the same saved files at four static angles."""

import argparse
import json
from pathlib import Path

from swiss_control_cubes import check_control_image, control_cube
from swiss_control_geometry import ANGLES, check_control_pose
from swiss_joint_reference import check_joint_result, joint_spec
from verify_layout import compare
from verify_step_import_mcp import stdio_session
from verify_swiss_draft_mcp import HOLDER_READBACK, check_xml
from verify_swiss_holder_audit import LATHE, expected_axial
from verify_swiss_manual_b_mcp import FIXTURES, IDENTITY, check_matrix
from verify_swiss_osd_assembly import (ASSEMBLE, ASSEMBLY_FLAGS, AXIS_SPEC, CONTROL_MANIFEST, NODE_IMAGE_POSES,
                                       TEMPLATE, artifact_directory, check_fields, check_handoff,
                                       check_local_images, digest, read_artifact)
from verify_swiss_osd_draft import check_kinematic_chains
from verify_swiss_osd_groups import BRANCHES, create_package
from verify_swiss_osd_package import call, fixture, posed_fixture, require
from verify_swiss_spindles import replace_matrix


HOME = 45.25
# First and second occurrences of each branch retain the same Y/Z intervals.
SHIFTS = (0, 0, 40, -30)
HEAD = {"rotating": ("AxisB", "rotatingToX1AtZero", "rotatingToB"),
        "fixed": ("AxisX1", "fixedToX1", "fixedToX1")}


def axes():
    rows = json.loads(AXIS_SPEC.read_text(encoding="utf-8"))
    rows.append(dict(role="Y2", parentRole="Base", axis="Y2", connection="Linear",
                     directionInBaseAtHome=[1, 0, 0], units="mm", min=0, max=1000,
                     limitsEnabled=True, control="Continues"))
    return joint_spec(rows, HOME, 0)


def write_sources(root, ref):
    head = {}
    for index, (branch, shift) in enumerate(zip(BRANCHES, SHIFTS, strict=True)):
        matrix = ref[HEAD[branch][1]].copy()
        matrix[3] += shift
        head[root / f"head-{index}.osd"] = control_cube(matrix, index)
    spindles = {
        root / "C1.osd": replace_matrix(fixture(), 14.25, -6.5, 37.75),
        root / "C2.osd": replace_matrix(posed_fixture(), -21.5, 8.25, 48.5),
    }
    nodes = {root / f"{role}.osd": replace_matrix(fixture(), *pose)
             for role, pose in NODE_IMAGE_POSES.items()}
    for path, data in (head | spindles | nodes).items():
        path.write_bytes(data)
    return head, spindles, nodes


def build(send, scratch, sources, config):
    head, spindles, nodes = sources
    items = [dict(path=str(path), sourceSha256=digest(data)) for path, data in head.items()]
    manifest, pin, parts, models = create_package(send, scratch, items)
    bindings = []
    for part, branch, raw in zip(parts, BRANCHES, head.values(), strict=True):
        compare(digest(raw), models[part["model"]])
        bindings.append(dict(nodeId=part["id"], branch=branch))

    def local_images(files, key):
        return [{key: p.stem, "path": str(p), "sourceSha256": digest(data), "units": "mm",
                 "frame": "axis-local" if key == "axis" else "node-local"} for p, data in files.items()]

    result = call(send, ASSEMBLE, path=str(manifest), manifestSha256=pin, setup=config,
                  assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=IDENTITY),
                  bindings=bindings[::-1], groupByBranch=True, rebaseTranslations=True, expectedAxes=axes(),
                  spindleImages=local_images(spindles, "axis"), nodeImages=local_images(nodes, "role"))
    check_fields(dict(schema="mm.swiss-osd-assembly/2", template=TEMPLATE, units="mm",
                      manifestSha256=pin, diagnostics=[], **ASSEMBLY_FLAGS), result, "assembly")
    return result, parts


def check_assembly(assembly, parts, sources, ref, config, scratch):
    head, spindles, nodes = sources
    directory = artifact_directory(assembly, scratch)
    xml = Path(assembly["xmlPath"])
    require(xml.parent == directory and xml.name == assembly["id"] + ".xml", "Unexpected XML path")
    data = read_artifact(xml)
    require(b"CHFileName" not in data, "Unexpected hull reference")
    skeleton = assembly["skeleton"]
    check_fields(dict(machineCoreVerified=True, manifestSha256=CONTROL_MANIFEST,
                      xmlSha256=digest(data), holderReadback=HOLDER_READBACK), skeleton, "skeleton")
    check_xml(xml, config, assembly["editorVersion"], assembly["guid"], set(),
              spindles=True, node_roles=list(NODE_IMAGE_POSES))
    check_kinematic_chains(data, skeleton["kinematicChains"], include_y2=True)
    check_joint_result(assembly, HOME, 0)
    files = {xml.name: data}
    head_data = list(head.values())
    for row, branch in zip(assembly["images"], HEAD, strict=True):
        parent, _, pose = HEAD[branch]
        indices = [i for i, value in enumerate(BRANCHES) if value == branch]
        relative = f"Images/{parent}.osd"
        saved = files[relative] = read_artifact(directory / relative)
        check_control_image(saved, ref[pose], SHIFTS[indices[1]], indices)
        check_matrix(row["localMatrixRowMajor"], ref[pose], relative)
        check_fields(dict(parentId=parent, branch=branch, model=relative, sha256=digest(saved),
                          status="ok", snapCount=16), row, parent)
        for source, i in zip(row["sources"], indices, strict=True):
            compare(dict(nodeId=parts[i]["id"], sourceModel=parts[i]["model"],
                         sourceOsdSha256=digest(head_data[i]), status="ok", snapCount=8,
                         translationToGroupMm=[SHIFTS[i], 0, 0]), source, f"{parent} source {i}")
    check_local_images(assembly, "spindleImages", directory, files, spindles, "axis", "axis-local")
    check_local_images(assembly, "nodeImages", directory, files, nodes, "role", "node-local")
    compare(11, len(files))
    compare([dict(path=p, size=len(files[p]), sha256=digest(files[p])) for p in sorted(files)],
            assembly["inventory"]["files"], "inventory")
    return directory, files


def audit_control(send, assembly, files):
    audit = check_handoff(send, assembly)
    check_fields(dict(linkCount=10, complete=False, shapeMatchChecked=False, collisionsChecked=False,
                      motionChecked=False, branchActivityChecked=False,
                      uniqueBytes=sum(len(b) for p, b in files.items() if p.endswith(".osd"))), audit, "audit")
    compare(10, len(audit["requiredBodies"]))
    for link in audit["links"]:
        parent = link["parentId"]
        require(link["referencesValid"] and link["ch"]["status"] == "unassigned", parent)
        check_fields(dict(status="ok", surfaceTriangles=24 if parent in ("AxisX1", "AxisB") else 4),
                     link["osd"], parent)
    result = call(send, "audit_machine_files", **assembly["auditArguments"],
                  swissHeadAnglesDeg=list(ANGLES), expectedAxes=axes())
    heads = result.pop("swissHeads")
    comparison = result.pop("xmlAxisComparison")
    check_fields(dict(matches=True, comparedCount=9, comparedFields=27, differences=[], unresolved=[]),
                 comparison, "XML axis parameters")
    compare(audit, result, "same files at all four angles")
    poses = []
    for angle, head in zip(ANGLES, heads, strict=True):
        compare(angle, head["angleDeg"], "requested angle order")
        holders = head["holders"]
        check_matrix(holders["lathe7"], LATHE, "fixed holder")
        check_matrix(holders["axial11"], expected_axial(angle, design=0), "rotating holder")
        pose = check_control_pose(head, angle)
        pose["holderOriginsInX1Mm"] = {name: matrix[3:12:4] for name, matrix in holders.items()}
        poses.append(pose)
    return dict(imageComparison=audit["imageComparison"], bodies=audit["requiredBodies"],
                uniqueBytes=audit["uniqueBytes"], poses=poses, complete=audit["complete"])


def verify(server, installation, root):
    root.mkdir()
    scratch = root / "temp"
    scratch.mkdir()
    ref = json.loads((FIXTURES / "type-a-cubes.json").read_text(encoding="utf-8"))
    config = dict(ref["setup"], initialDeg=HOME)
    sources = write_sources(root, ref)
    with stdio_session(server, installation, root, scratch) as send:
        assembly, parts = build(send, scratch, sources, config)
    directory, files = check_assembly(assembly, parts, sources, ref, config, scratch)
    with stdio_session(server, root / "absent", root, scratch) as send:
        audit = audit_control(send, assembly, files)
    saved = {directory / name: raw for name, raw in files.items()}
    for group in (*sources, saved):
        for path, data in group.items():
            require(read_artifact(path) == data, f"Changed file {path}")

    report = dict(template=TEMPLATE, setup=config, manifestSha256=assembly["manifestSha256"],
                  images=[row for row in assembly["inventory"]["files"] if row["path"].endswith(".osd")],
                  axisComparison=assembly["axisComparison"], **audit, **ASSEMBLY_FLAGS)
    for name, value in (("swiss-osd-assembly.json", assembly), ("control-checks.json", report)):
        with (root / name).open("x", encoding="utf-8") as file:
            json.dump(value, file, indent=2)
    return dict(manifestSha256=report["manifestSha256"], editorVersion=assembly["editorVersion"],
                axes=report["axisComparison"]["actualCount"], images=report["imageComparison"]["matchedCount"],
                uniqueBytes=report["uniqueBytes"], angles=ANGLES, complete=report["complete"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serverDll", type=Path)
    parser.add_argument("installation", type=Path, help="MachineMaker directory matching MM_CAM_EXE")
    parser.add_argument("newScratch", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.serverDll.resolve(strict=True), args.installation.resolve(strict=True),
                            args.newScratch.resolve())))
