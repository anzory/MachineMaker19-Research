"""Repackage the synthetic split head in reverse order and check the customHead workflow."""
import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET

from swiss_holder_reference import expected_xml
from verify_exchange import stdio_session
from verify_layout import compare
from verify_swiss_manual_b_mcp import check_matrix, check_number, multiply, rotate_about_center
from verify_swiss_osd_assembly import ASSEMBLY_FLAGS, artifact_directory, check_fields, digest, read_artifact
from verify_swiss_osd_package import call, require
from verify_swiss_split_clearance import CENTER, PINS
from verify_swiss_split_machine import check_audit_axes, split_assembly_request, split_head_request, with_linear_limits


def expected_pins(request, images):
    """Derive schema locations from the requested tree, never the writer's readback."""
    ref = images["headReference"]
    compare(request["setup"], ref["setup"], "preview setup")
    hashes = {"AxisB": ref["axisBSha256"], "AxisX1": ref["axisX1Sha256"]}
    for item in request["spindleImages"] + request["nodeImages"]:
        role = item.get("axis") or item["role"]
        node = "Schema" if role == "Base" else "Axis" + role
        require(node not in hashes, f"Repeated input {node}")
        hashes[node] = item["sourceSha256"]
    compare(10, len(hashes), "input nodes")
    paths = {"Schema": ["Schema"]}
    # The fixture specifies parents before children, independently of OSD order.
    for row in request["expectedAxes"]:
        parent = row["parentRole"]
        node = "Axis" + row["role"]
        paths[node] = paths["Schema" if parent == "Base" else "Axis" + parent] + [node]
    compare(sorted(paths), sorted(hashes), "input roles")
    return {node: dict(parentId=node, sha256=value, schemaIndex=0, schemaPath=paths[node])
            for node, value in hashes.items()}


def check_holder_origins(pose, angle):
    # Independent X1 reference, in mm, for this split-head fixture only.
    # https://github.com/Dizory/MachineMaker19-Research/pull/1#issuecomment-7731840438
    expected = {"lathe7": (7.25, -9.25, 40.25)}
    if angle == 30:
        expected["axial11"] = (17.75, 1.712812921, 55.049038106)
    for key, origin in expected.items():
        matrix = pose["holders"][key]
        for index, value in zip((3, 7, 11), origin, strict=True):
            check_number(matrix[index], value, f"{key}[{index}] in X1 at B={angle}")


def check_design_offset(neutral, poses):
    """Keep both OSD files fixed. Change only the XML design angle from 0 to 12.5."""
    for angle, pose in zip((0, 12.5, 30, 90), poses, strict=True):
        effective = angle - 12.5
        check_fields(dict(frame="X1", units="mm", initialDeg=30, designDeg=12.5, angleDeg=angle),
                     pose, f"B={angle}")
        check_number(pose["effectiveDeg"], effective, f"effective angle at B={angle}")
        check_matrix(pose["fixedToX1"], neutral["fixedToX1"], "fixed mesh")
        check_matrix(pose["holders"]["lathe7"], neutral["holders"]["lathe7"], "fixed holder")
        # Rotate the X1 frame measured at zero exactly once, including its orientation.
        rotation = rotate_about_center(effective, CENTER)
        check_matrix(pose["rotatingToX1"], multiply(rotation, neutral["rotatingToX1"]), "moving mesh")
        check_matrix(pose["holders"]["axial11"], multiply(rotation, neutral["holders"]["axial11"]),
                     f"moving holder at B={angle}")
        check_number(pose["surfaceSeparation"]["gapMm"], 0.5, "gap with changed design")


def check_saved_head(send, images, head_audit_arguments):
    """Use the original preview, independently of the final assembly inventory."""
    audit = call(send, "audit_machine_files", **head_audit_arguments, expectedSwissHead=images["headReference"])
    compare(dict(matches=True, differences=[]), audit["headComparison"], "saved head")
    require(audit["imageComparison"]["matches"] is True, "assembly inventory mismatch")
    for before, after in zip(images["swissHeads"], audit["swissHeads"], strict=True):
        for field in ("angleDeg", "effectiveDeg"):
            check_number(after[field], before[field], field)
        for field in ("fixedToX1", "rotatingToX1"):
            check_matrix(after[field], before[field], field)
        for key in ("lathe7", "axial11"):
            check_matrix(after["holders"][key], before["holders"][key], key)
        for field in ("fixedBoundsMm", "rotatingBoundsMm", "surfaceSeparation"):
            compare(before[field], after[field], field)
    return audit


def synthetic_xml(setup, axes):
    """Minimal audit input, not a MachineMaker export or an installable machine."""
    def fields(node, **values):
        for key, value in values.items():
            ET.SubElement(node, key, DefaultValue=str(value))

    root = ET.Element("SCCollection")
    machine = ET.SubElement(root, "SCType", Type="SwissLathe2ChannelTemplate", Enabled="True")
    dims = ET.SubElement(machine, "MachineDimensions")
    x, y, z = setup["centerInX1Mm"]
    fields(ET.SubElement(dims, "BAxis"), Enabled=True, CenterX=x, CenterY=y, CenterZ=z)
    holders = setup["holderPositionsMm"]
    lathe, axial = expected_xml(holders["lathe7"], holders["axial11"])
    for block, number, (x, y, z) in (("LatheTools", 7, lathe), ("AxialTools", 11, axial)):
        group = ET.SubElement(dims, block)
        fields(group, OffsetX=0, OffsetY=0, OffsetZ=0, Step=0)
        if number == 11:
            fields(group, StepY=0, Thickness=setup["thicknessMm"])
        fields(ET.SubElement(group, "Tool1"), N=number, Enabled=True, X=x, Y=y, Z=z)
        for index in range(2, 10):
            fields(ET.SubElement(group, f"Tool{index}"), Enabled=False)
    state = ET.SubElement(machine, "MachineStateParameters")
    for row in axes:
        if row["axis"] != "B":
            fields(ET.SubElement(state, "Axis" + row["axis"] + "Pos"), Min=row["min"], Max=row["max"],
                   InitialValue=row["home"])
    joint = ET.SubElement(state, "AxisBPos")
    fields(joint, AxisControl="Manual", Min=0, Max=90, InitialValue=setup["initialDeg"],
           DesignTimeValue=setup["designDeg"])
    schema = ET.SubElement(machine, "Schema")
    ET.SubElement(schema, "SCType", ID="MechanismType", DefaultValue="SwissType2FBMachine")
    fields(schema, ImageFile="Base.osd")
    nodes = {"Schema": schema}
    for axis, parent in (("Y1", "Schema"), ("Y2", "Schema"), ("X2", "Schema"), ("Z1", "Schema"),
                         ("Z2", "X2"), ("C1", "Z1"), ("C2", "Z2")):
        nodes[axis] = ET.SubElement(nodes[parent], "Axis" + axis)
        fields(nodes[axis], ImageFile=axis + ".osd")
    fixed = ET.SubElement(nodes["Y1"], "AxisX1")
    fields(fixed, ImageFile="AxisX1.osd")
    ET.SubElement(ET.SubElement(ET.SubElement(fixed, "ODTools"), "ODTurnToolsBlock"), "ODTurnTools")
    moving = ET.SubElement(fixed, "AxisB")
    fields(moving, ImageFile="AxisB.osd")
    ET.SubElement(ET.SubElement(ET.SubElement(moving, "AxialBlock"), "AxialBlockNode"), "MainAxialTools")
    return ET.tostring(root, encoding="utf-8")


def prepare_custom_head(server, root):
    tmp, temp = root / "TMP", root / "TEMP"
    tmp.mkdir()
    temp.mkdir()
    with patch.dict(os.environ, TMP=str(tmp), TMPDIR=str(tmp), TEMP=str(temp)):
        with stdio_session(server, root / "absent") as send:
            seed = call(send, "prepare_swiss_control_example", splitHead=True)
            source = artifact_directory(seed, tmp)
            items = []
            for name in ("part-0002.osd", "part-0001.osd"):
                path = source / name
                items.append(dict(path=str(path), sourceSha256=digest(read_artifact(path))))
            package = call(send, "create_osd_package", items=items, units="mm", placementFrame="assembly-zero")
            manifest = Path(package["manifestPath"])
            require(manifest.is_relative_to(tmp), "Manifest outside scratch")
            compare(package["manifestSha256"], digest(read_artifact(manifest)), "manifest pin")
            rotating, fixed = package["entries"]
            compare([item["sourceSha256"] for item in items],
                    [rotating["sourceSha256"], fixed["sourceSha256"]], "source order")
            head = split_head_request(manifest.parent)
            head.update(path=str(manifest), manifestSha256=package["manifestSha256"], bindings=[
                dict(nodeId=fixed["nodeId"], branch="fixed"),
                dict(nodeId=rotating["nodeId"], branch="rotating"),
            ])
            head["setup"]["initialDeg"] = 30
            result = call(send, "prepare_swiss_control_example", splitHead=True, customHead=head, acceptanceSetup=True)
            directory = artifact_directory(result, tmp)
            check_fields(dict(source="customHead", headPackageVerified=False, usesDefaultHolderPositions=False,
                              manifestSha256=head["manifestSha256"], **ASSEMBLY_FLAGS), result, "prepared")
            compare(head, result["previewArguments"], "preview")
            compare(head, result["imageArguments"], "images")
            compare(dict(head, swissHeadAnglesDeg=[0, 30, 90]), result["headImageArguments"], "poses")
            expected = with_linear_limits(split_assembly_request(directory, head))
            next(row for row in expected["expectedAxes"] if row["role"] == "B")["home"] = 30
            expected.update(generateCh=True, toolChangeMm=dict(x1=0, z1=-100, z2=0))
            compare(expected, result["assemblyArguments"], "assembly")
            extras = expected["spindleImages"] + expected["nodeImages"]
            compare(sorted(Path(row["path"]).name for row in extras),
                    sorted(p.name for p in directory.iterdir()), "template files")
            for row in extras:
                compare(row["sourceSha256"], digest(read_artifact(Path(row["path"]))), "template image")

        # A new session must accept the prepared requests unchanged. Never invoke the native writer.
        with stdio_session(server, root / "absent") as send:
            preview = call(send, "preview_swiss_osd_package", **result["previewArguments"])
            compare({fixed["nodeId"]: "AxisX1", rotating["nodeId"]: "AxisB"},
                    {row["nodeId"]: row["parentId"] for row in preview["placements"]}, "branches")
            images = call(send, "create_swiss_osd_images", **result["headImageArguments"])
            output = artifact_directory(images, tmp)
            compare(PINS, {name: digest(read_artifact(output / name)) for name in PINS}, "localized OSDs")
            for angle, pose in zip([0, 30, 90], images["swissHeads"], strict=True):
                check_number(pose["angleDeg"], angle, "B")
                check_holder_origins(pose, angle)
                gap = pose["surfaceSeparation"]
                compare("separated", gap["status"], "separation")
                check_number(gap["gapMm"], 0.5, "gap")
            compare(head["manifestSha256"], digest(read_artifact(manifest)), "unchanged manifest")
            compare(dict(setup=head["setup"], axisX1Sha256=PINS["AxisX1.osd"], axisBSha256=PINS["AxisB.osd"]),
                    images["headReference"], "preview reference")

        return result["assemblyArguments"], images


def verify(server, root):
    expected, images = prepare_custom_head(server, root)
    tmp, temp = root / "TMP", root / "TEMP"
    output = artifact_directory(images, tmp)
    extras = expected["spindleImages"] + expected["nodeImages"]
    with patch.dict(os.environ, TMP=str(tmp), TMPDIR=str(tmp), TEMP=str(temp)):
        # Audit a fresh XML and the preview's two local OSDs with no session state.
        with stdio_session(server, root / "absent") as send:
            pins = expected_pins(expected, images)
            for item in extras:
                src = Path(item["path"])
                with (output / src.name).open("xb") as stream:
                    stream.write(read_artifact(src))
            axes = expected["expectedAxes"]

            def arguments(filename, setup):
                xml = output / filename
                with xml.open("xb") as stream:
                    stream.write(synthetic_xml(setup, axes))
                return dict(path=str(xml), sourceSha256=digest(read_artifact(xml)), requiredBodies=list(pins),
                            swissHeadAnglesDeg=[0, 30, 90], expectedAxes=axes, expectedImages=list(pins.values()))

            audit = check_saved_head(send, images, arguments("reference.xml", expected["setup"]))
            check_audit_axes(audit, axes, angles=[0, 30, 90])
            compare(10, audit["imageComparison"]["matchedCount"], "all OSDs")
            require(audit["complete"] is False, "Synthetic fixture has no CH")
            changed = arguments("changed.xml", dict(expected["setup"], designDeg=12.5))
            changed["swissHeadAnglesDeg"] = [0, 12.5, 30, 90]
            audit = call(send, "audit_machine_files", **changed, expectedSwissHead=images["headReference"])
            require(audit["imageComparison"]["matches"] is True, "OSDs changed")
            require(audit["xmlAxisComparison"]["matches"] is True, "limits or Home changed")
            compare(dict(matches=False, differences=["designDeg"]), audit["headComparison"], "changed B")
            check_design_offset(images["swissHeads"][0], audit["swissHeads"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-custom-head-") as directory:
        verify(args.server.resolve(strict=True), Path(directory).resolve())
    print("Custom head passed: reversed OSDs, eight template images, three poses, synthetic XML and changed B detected")
