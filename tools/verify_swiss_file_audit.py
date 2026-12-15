"""Audit one saved ten-image Type A example without loading it in a native host."""
import argparse
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from osd_exchange_fixture import POINTS
from verify_layout import compare
from verify_step_import_mcp import stdio_session
from verify_swiss_final_load import MANIFEST, image_path, snapshot
from verify_swiss_manual_b_mcp import CENTER, FIXTURES, check_matrix, check_number, multiply, rotate_about_center, setup
from verify_swiss_osd_assembly import check_axis_comparison, check_kinematic_chains, digest, read_artifact
from verify_swiss_osd_package import ASSEMBLY_TO_X1, BRANCHES, PARENTS, call, check_vector, require, verify_snaps
from verify_swiss_placements_mcp import check_point, transform_point


SOURCE_PINS = {
    "fixed": "f0bfa45f3e60d7e44fb7fe05251507ca8b73e8272b906a7b47ee5b62624708eb",
    "rotating": "532088b758bfd59f9ed0983e12ad1b94fa84297cacc5def62d0a068f9d7d3ef3",
}
SNAP_FIELDS = ("snapCount", "snapPreview", "hasMoreSnaps")


def original_package(send, source_directory, scratch, images):
    sources = {}
    items = []
    for branch in BRANCHES:
        filename = f"{branch}.osd"
        pin = SOURCE_PINS[branch]
        content = read_artifact(source_directory / filename)
        compare(pin, digest(content), f"{filename} source hash")
        compare(pin, images[branch]["sourceOsdSha256"], f"{filename} receipt hash")
        path = scratch / filename
        path.write_bytes(content)
        sources[branch] = content
        items.append(dict(path=str(path), sourceSha256=pin))
    package = call(send, "create_osd_package", units="mm", items=items)
    manifest = Path(package["manifestPath"]).resolve(strict=True)
    require(manifest.is_relative_to(scratch), "Manifest outside scratch")
    raw = read_artifact(manifest)
    compare(MANIFEST, digest(raw), "Original manifest hash")
    compare(MANIFEST, package["manifestSha256"], "Reported original manifest hash")
    document = json.loads(raw)
    compare(["mm.assembly/1", "mm", []], [document["schema"], document["units"], document["diagnostics"]],
            "Original manifest")
    nodes = [node for node in document["nodes"] if node["model"] is not None]
    bindings = []
    for branch, node, model in zip(BRANCHES, nodes, document["models"], strict=True):
        image = images[branch]
        compare(image["nodeId"], node["id"], f"{branch} manifest node")
        compare(image["sourceModel"], node["model"], f"{branch} manifest model")
        compare(node["model"], model["path"], f"{branch} model path")
        compare(SOURCE_PINS[branch], model["sha256"], f"{branch} model hash")
        require(read_artifact(manifest.parent / node["model"]) == sources[branch],
                f"{branch}: packaged model differs from source OSD")
        bindings.append(dict(nodeId=node["id"], branch=branch))
    return dict(path=str(manifest), manifestSha256=MANIFEST, bindings=bindings,
                assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1))


def check_snap_preview(actual, placement, count, label):
    expected = {field: placement[field] for field in SNAP_FIELDS}
    require(isinstance(actual, dict), f"{label}: expected a Snap object")
    compare(sorted(expected), sorted(actual), f"{label} fields")
    for field, value in (("snapCount", count), ("hasMoreSnaps", count > 8)):
        compare(value, expected[field], f"{label} package {field}")
        compare(value, actual[field], f"{label} audit {field}")
    expected_records, actual_records = expected["snapPreview"], actual["snapPreview"]
    require(isinstance(actual_records, list) and isinstance(expected_records, list)
            and len(actual_records) == len(expected_records) == min(count, 8),
            f"{label}: wrong Snap preview length")
    for index, (wanted, record) in enumerate(zip(expected_records, actual_records, strict=True)):
        name = f"{label}.snapPreview[{index}]"
        compare(sorted(wanted), sorted(record), f"{name} fields")
        compare(index, wanted["index"], f"{name} package index")
        for field in ("index", "offset", "opcode", "kind"):
            compare(wanted[field], record[field], f"{name}.{field}")
        check_vector(record["readerNormal"], wanted["readerNormal"], f"{name}.readerNormal")
        geometry = record["geometry"]
        compare(sorted(wanted["geometry"]), sorted(geometry), f"{name}.geometry fields")
        for field, value in wanted["geometry"].items():
            check = check_number if field == "radius" else check_vector
            check(geometry[field], value, f"{name}.geometry.{field}")


def check_bounds(bounds, matrix, label):
    axes = list(zip(*(transform_point(matrix, p) for p in POINTS), strict=True))
    lower, upper = bounds
    check_vector(lower, list(map(min, axes)), label + " min")
    check_vector(upper, list(map(max, axes)), label + " max")


def check_surface_separation(actual, fixed_matrix, rotating_matrix, effective_deg, label):
    tolerance = 1e-8
    require(isinstance(actual, dict), f"{label}: expected a separation object")
    compare(["gapMm", "normalInX1", "status"], sorted(actual), f"{label} fields")
    radians = math.radians(effective_deg)
    sine, cosine = math.sin(radians), math.cos(radians)
    axes = ((1, 0, 0), (0, 1, 0), (0, 0, 1), (0, cosine, sine), (0, -sine, cosine))
    fixed_vertices = [transform_point(fixed_matrix, point) for point in POINTS]
    rotating_vertices = [transform_point(rotating_matrix, point) for point in POINTS]
    candidates = []
    for axis in axes:
        fixed = [math.fsum(a * b for a, b in zip(point, axis, strict=True)) for point in fixed_vertices]
        rotating = [math.fsum(a * b for a, b in zip(point, axis, strict=True)) for point in rotating_vertices]
        candidates.append((min(rotating) - max(fixed), axis))
        candidates.append((min(fixed) - max(rotating), tuple(-value for value in axis)))

    largest_gap = max(gap for gap, _ in candidates)
    if largest_gap <= tolerance:
        compare(dict(status="inconclusive", gapMm=None, normalInX1=None), actual, label)
        return

    compare("separated", actual["status"], f"{label} status")
    check_number(actual["gapMm"], largest_gap, f"{label} gap")
    require(actual["gapMm"] > tolerance, f"{label}: expected a gap above {tolerance} mm")
    normal = actual["normalInX1"]
    require(isinstance(normal, list) and len(normal) == 3 and all(type(value) in (int, float) for value in normal),
            f"{label}: expected three numeric normal coordinates")
    require(any(gap > tolerance and math.isclose(gap, largest_gap, rel_tol=0, abs_tol=tolerance)
                and all(math.isclose(value, expected, rel_tol=0, abs_tol=tolerance)
                        for value, expected in zip(normal, axis, strict=True))
                for gap, axis in candidates),
            f"{label}: normal {normal!r} does not match a largest gap from fixed to rotating")


def verify(server, receipt, head=False):
    assembly = json.loads(read_artifact(receipt))
    reference = json.loads((FIXTURES / "type-a-final-home.json").read_text(encoding="utf-8"))
    pins = {role: row["sha256"] for role, row in reference["images"].items()}
    ids = {"Schema" if role == "Base" else "Axis" + role: role for role in pins}
    original = snapshot(assembly, receipt.parent, pins)
    check_axis_comparison(assembly, True, "assembly", 9)
    xml = read_artifact(Path(assembly["xmlPath"]))
    # Only the small generated file with the ten known references and no CH files is in scope.
    require(len(xml) == 10732 and b"<!" not in xml and b"CHFileName" not in xml, "Unexpected XML profile")
    links = list(ET.fromstring(xml).iter("ImageFile"))
    compare(sorted(image_path(role) for role in pins),
            sorted(node.attrib["DefaultValue"].replace("\\", "/") for node in links), "XML images")
    check_kinematic_chains(xml, assembly["skeleton"]["kinematicChains"], include_y2=True)
    inputs = dict(path=assembly["xmlPath"], sourceSha256=original["xmlSha256"], requiredBodies=list(ids))
    with TemporaryDirectory(prefix="swiss-audit-") as temp, stdio_session(server, temp, temp, temp) as send:
        audit = call(send, "audit_machine_files", **inputs)
        require("swissHead" not in audit and audit["schema"] == "mm.machine-files/1", "Unexpected legacy audit")
        require(audit["sourceSha256"] == original["xmlSha256"] and audit["linkCount"] == 10
                and audit["uniqueBytes"] == 6832, "Inventory mismatch")
        for field in ("complete", "branchActivityChecked", "shapeMatchChecked", "motionChecked", "collisionsChecked"):
            require(audit[field] is False, field)
        compare([dict(id=key, status="ch_required", linkCount=1) for key in ids], audit["requiredBodies"])
        compare(sorted(ids), sorted(row["parentId"] for row in audit["links"]))
        for row in audit["links"]:
            role = ids[row["parentId"]]
            osd = row["osd"]
            require(row["referencesValid"] and row["ch"]["status"] == "unassigned", role)
            compare(dict(status="ok", sha256=pins[role], byteCount=523 if role == "B" else 701,
                         surfaceTriangles=4, reference=image_path(role).replace("/", "\\")), osd, role)

        poses = []
        if head:
            fixed, rotating = (next(row for row in assembly["images"] if row["parentId"] == key)
                               for key in PARENTS)
            images = dict(zip(BRANCHES, (fixed, rotating), strict=True))
            package = original_package(send, receipt.parent, Path(temp).resolve(strict=True), images)
            # The stored B image is in node coordinates. At zero effective rotation the node's
            # local X points down Z and its local Z points along positive X in the X1 frame.
            neutral = [0, 0, 1, CENTER[0], 0, 1, 0, CENTER[1], -1, 0, 0, CENTER[2], 0, 0, 0, 1]
            for angle in (0, 12.5, 45.25, 90):
                result = call(send, "audit_machine_files", **inputs, swissHeadDeg=angle)
                pose = result.pop("swissHead")
                compare(audit, result, "unchanged audit")
                first = pose.pop("fixedToX1")
                second = pose.pop("rotatingToX1")
                check_bounds(pose.pop("fixedBoundsMm"), first, "fixed")
                check_bounds(pose.pop("rotatingBoundsMm"), second, "rotating")
                separation = pose.pop("surfaceSeparation")
                snaps = {branch: pose.pop(f"{branch}Snaps") for branch in BRANCHES}
                check_number(pose.pop("effectiveDeg"), angle - 12.5, "effective angle")
                compare(dict(frame="X1", units="mm", initialDeg=45.25, designDeg=12.5,
                             centerInX1Mm=CENTER, angleDeg=angle), pose)
                rotation = rotate_about_center(angle - 12.5, CENTER)
                check_matrix(first, fixed["localMatrixRowMajor"], f"{angle:g}° fixed audit pose")
                check_matrix(second, multiply(rotation, multiply(neutral, rotating["localMatrixRowMajor"])),
                             f"{angle:g}° rotating audit pose")
                check_surface_separation(separation, first, second, angle - 12.5, f"{angle:g}° surface separation")
                point = transform_point(second, reference["sampleInOsd"])
                check_point(transform_point(first, reference["sampleInOsd"]), reference["images"]["X1"]["point"], "X1")
                check_point(point, transform_point(rotation, (34.75, 8.25, 76.25)), "B")
                if angle == 45.25:
                    check_point(point, reference["images"]["B"]["point"], "B at Home")
                preview = call(send, "preview_swiss_osd_package", **package, setup=setup(angle, 12.5))
                label = f"{angle:g}° package preview"
                compare(["X1", "mm", MANIFEST], [preview["frame"], preview["units"], preview["manifestSha256"]], label)
                check_number(preview["effectiveDeg"], angle - 12.5, f"{label} effective angle")
                for branch, placement, matrix in zip(BRANCHES, preview["placements"], (first, second), strict=True):
                    image = images[branch]
                    compare([branch, image["nodeId"], image["parentId"], SOURCE_PINS[branch]],
                            [placement["branch"], placement["nodeId"], placement["parentId"], placement["sha256"]],
                            f"{label} {branch} placement identity")
                    check_matrix(placement["matrixRowMajor"], matrix, f"{angle:g}° {branch} pose")
                    check_snap_preview(snaps[branch], placement, image["snapCount"],
                                       f"{angle:g}° {branch} Snap")
                # The two MCP paths share a projector. Also verify the actual fixture records independently.
                verify_snaps(snaps["fixed"], False, 0, CENTER, "X1")
                tip, = snaps["rotating"]["snapPreview"]
                compare("point", tip["kind"], "B Snap kind")
                check_vector(tip["geometry"]["position"], point, "B Snap position")
                radians = math.radians(angle - 12.5)
                normal = (0, -math.sin(radians), math.cos(radians))
                check_vector(tip["geometry"]["normal"], normal, "B Snap normal")
                check_vector(tip["readerNormal"], tuple(-v for v in normal), "B Snap reader normal")
                poses.append(dict(angleDeg=angle, pointOnBInX1Mm=point,
                                  normalOnBInX1=tip["geometry"]["normal"],
                                  surfaceSeparation=separation,
                                  snapCounts={branch: value["snapCount"] for branch, value in snaps.items()}))
    require(snapshot(assembly, receipt.parent, pins) == original, "Changed package")
    return dict(editorVersion=assembly["editorVersion"], audit=audit, poses=poses)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("receipt", type=Path, help="swiss-osd-assembly.json from --node-images all --spindles --check-axes")
    parser.add_argument("--head", action="store_true", help="Compare swissHeadDeg poses, bounds, separation and Snaps")
    args = parser.parse_args()
    print(json.dumps(verify(args.server.resolve(strict=True), args.receipt.resolve(strict=True), args.head), indent=2))
