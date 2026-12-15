"""Verify the saved Swiss Type A probe with two CH bodies and an empty Y2."""

import argparse
import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from osd_exchange_fixture import triangles
from prepare_swiss_hulls import check_hull_records
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_swiss_manual_b_mcp import check_matrix
from verify_swiss_osd_assembly import (
    CONTROL_MANIFEST, TEMPLATE, artifact_directory, check_axis_comparison, check_comparison,
    check_fields, digest, expected_handoff, image_schema_paths, read_artifact,
)
from verify_swiss_osd_draft import check_kinematic_chains
from verify_swiss_osd_package import require


def verify(root, result, audit):
    root = Path(root).resolve(strict=True)
    check_fields(dict(schema="mm.swiss-osd-assembly/1", template=TEMPLATE, units="mm",
                      diagnostics=[]), result, "assembly")
    check_axis_comparison(result, True, "assembly", count=8)
    check_fields(dict(schema="mm.machine-files/1", complete=True, linkCount=3,
                      branchActivityChecked=False, shapeMatchChecked=False,
                      motionChecked=False, collisionsChecked=False), audit, "audit")
    check_comparison(audit, [], "image pins", count=3)
    compare(dict(matches=True, expectedCount=8, comparedCount=8, comparedFields=24,
                 kinematicsChecked=False, unitsChecked=False, differences=[], unresolved=[]),
            audit["xmlAxisComparison"], "audited axes")

    directory = artifact_directory(result, root / "TMP")
    require(directory.parent == root / "TMP" and directory.name.startswith("MachineMakerSwissImages-"),
            "Unexpected assembly directory")
    require(re.fullmatch(r"MM_[a-f0-9]{32}", result["id"]), "Unexpected machine ID")
    xml_name = result["id"] + ".xml"
    compare(str(directory / xml_name), result["xmlPath"], "XML path")
    bodies = ["AxisX1", "AxisB"]
    parents = [*bodies, "AxisY2"]
    osds = {parent: f"Images/{parent}.osd" for parent in parents}
    hulls = {parent: f"Images/{parent}.ch" for parent in bodies}
    paths = sorted([*osds.values(), *hulls.values()])
    compare(sorted(["Images", xml_name]), sorted(p.name for p in directory.iterdir()), "package")
    images = directory / "Images"
    require(images.resolve(strict=True) == images and images.is_dir(), "Unexpected Images directory")
    compare([Path(path).name for path in paths],
            sorted(p.name for p in images.iterdir()), "image files")
    files = {path: read_artifact(directory / path) for path in [*paths, xml_name]}
    hashes = {path: digest(data) for path, data in files.items()}
    compare(dict(schema="mm.swiss-files/1", files=[
        dict(path=path, size=len(files[path]), sha256=hashes[path]) for path in sorted(files)
    ]), result["inventory"], "inventory")
    compare(hashes[xml_name], audit["sourceSha256"], "audited XML")
    compare(sum(len(files[path]) for path in paths), audit["uniqueBytes"], "audited image bytes")

    skeleton = result["skeleton"]
    check_fields(dict(machineCoreVerified=True, xmlSha256=hashes[xml_name],
                      manifestSha256=CONTROL_MANIFEST), skeleton, "skeleton")
    chains = skeleton["kinematicChains"]
    check_kinematic_chains(files[xml_name], chains, include_y2=True)
    schema_paths = image_schema_paths(chains)
    machine, = ET.fromstring(files[xml_name]).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    compare(result["id"], machine.get("ID"), "XML machine ID")
    compare("True", machine.find("MachineDimensions/Y2Axis").get("DefaultValue"), "enabled Y2")
    links = audit["links"]
    compare(sorted(parents), sorted(link["parentId"] for link in links), "audit links")
    compare([dict(id=parent, status="ok", linkCount=1) for parent in bodies],
            audit["requiredBodies"], "required bodies")
    compare(sorted(bodies), sorted(row["parentId"] for row in result["images"]), "body images")
    require(not result.get("spindleImages"), "Unexpected spindle images")

    empty = osds["AxisY2"]
    source = read_artifact(root / "empty.osd")
    require(source == files[empty], "Y2 OSD differs from the saved source")
    row, = result["nodeImages"]
    check_fields(dict(role="Y2", parentId="AxisY2", model=empty, frame="node-local", units="mm",
                      sourceSha256=hashes[empty], sha256=hashes[empty], status="EMPTY_AXIS",
                      snapCount=0), row, "empty Y2")
    _, pose, _ = split_pose(source)
    require(pose is not None, "Y2 source Matrix missing")
    check_matrix(row["localMatrixRowMajor"], pose, "Y2 source Matrix")

    bindings = []
    generated = []
    for link in links:
        parent = link["parentId"]
        osd, ch = osds[parent], hulls.get(parent)
        schema_path = schema_paths[parent]
        node = machine.find("/".join(schema_path))
        image, = node.findall("ImageFile")
        bindings.append(image)
        osd_reference = osd.replace("/", "\\")
        ch_reference = ch.replace("/", "\\") if ch else None
        compare(osd_reference, image.get("DefaultValue"), f"{parent} XML OSD")
        compare(ch_reference, image.get("CHFileName"), f"{parent} XML CH")
        check_fields(dict(schemaPath=schema_path, schemaIndex=0, referencesValid=True), link, parent)
        vertices = triangles(files[osd])
        require(len(vertices) % 3 == 0 and bool(vertices) == bool(ch), f"{parent}: unexpected OSD surface")
        compare(dict(reference=osd_reference, status="ok" if ch else "metadata_only",
                     sha256=hashes[osd], byteCount=len(files[osd]),
                     surfaceTriangles=len(vertices) // 3 if ch else None), link["osd"], osd)
        expected_ch = dict(reference=None, status="unassigned", sha256=None, byteCount=None, hullData=None)
        if ch:
            row, = (row for row in result["images"] if row["parentId"] == parent)
            check_fields(dict(model=osd, sha256=hashes[osd], status="ok"), row, osd)
            _, pose, _ = split_pose(files[osd])
            require(pose is not None, f"{parent}: missing OSD matrix")
            check_matrix(row["localMatrixRowMajor"], pose, f"{parent} OSD matrix")
            geometry = {key.lower(): value for key, value in check_hull_records(files[osd], files[ch]).items()}
            require(geometry["hulls"] > 0, f"{parent}: empty CH")
            expected_ch = dict(reference=ch_reference, status="ok", sha256=hashes[ch],
                               byteCount=len(files[ch]), hullData=geometry)
            generated.append(dict(model=ch, sourceOsdSha256=hashes[osd], sha256=hashes[ch], geometry=geometry))
        compare(expected_ch, link["ch"], f"{parent} audited CH")
    compare(set(bindings), set(machine.iter("ImageFile")), "XML image bindings")
    compare(sorted(generated, key=lambda row: row["model"]),
            sorted(result["generatedCh"], key=lambda row: row["model"]), "generated CH")

    handoff = expected_handoff(result)
    # Y2 was requested only as a model, without a Y2 axis specification or travel override.
    for pin in handoff["expectedImages"]:
        if pin["parentId"] == "AxisY2":
            pin.update(schemaPath=None, schemaIndex=None)
    args = result["headAuditArguments"]
    check_fields(handoff, args, "head audit arguments")
    compare(handoff, result["auditArguments"], "audit arguments")
    axes = {node["axis"]: (node, chain[index - 1]["role"])
            for name, chain in chains.items() if name != "y2"
            for index, node in enumerate(chain) if node["axis"] is not None}
    compare(sorted(axes), sorted(row["axis"] for row in args["expectedAxes"]), "compared axis addresses")
    for row in args["expectedAxes"]:
        node, parent = axes[row["axis"]]
        compare(dict(node["joint"], role=node["role"], parentRole=parent, axis=node["axis"],
                     connection=node["connection"]), row, f"{node['axis']} comparison input")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory of the saved synthetic probe")
    root = parser.parse_args().directory.resolve()
    try:
        verify(root, *(json.loads(read_artifact(root / name)) for name in ("response.json", "audit.json")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError) as error:
        parser.exit(1, f"Verification failed: {error}\n")
    print("OK: preserved empty Y2 OSD, Y2 kinematic chain, 8 compared axes, and 2 verified CH files")
