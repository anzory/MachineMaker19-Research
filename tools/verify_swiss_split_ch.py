"""Replay the MM-08 split Type A MCP receipts offline, or explicitly record a fresh run."""

import argparse
import json
import os
import re
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from prepare_swiss_hulls import OSD_REFERENCES, check_hull_records
from swiss_split_ch_pair import check_pair, pair_arguments
from verify_exchange import stdio_session
from verify_layout import compare
from verify_swiss_manual_b_mcp import FIXTURES
from verify_swiss_osd_assembly import (
    ASSEMBLY_FLAGS, CONTROL_MANIFEST, TEMPLATE, artifact_directory, check_axis_comparison, check_comparison,
    check_fields, digest, expected_handoff, read_artifact,
)
from verify_swiss_osd_draft import check_kinematic_chains
from verify_swiss_osd_package import call, require
from verify_swiss_split_machine import (
    ANGLES, check_audit_axes, check_linear_xml, check_relative_travel,
    split_assembly_request, split_head_request, with_linear_limits,
)

TOOL_CHANGE = dict(x1=0, z1=-100, z2=0)
# SHA-256 over sorted ASCII "basename sha256\n" records for the 20 acceptance images.
IMAGE_SET = "5d953d4b668cbfeaa4cf3982bfd95efad829f357de8de8d3e3a45309fe1ffaa5"
IMAGE_NAMES = sorted(Path(model).with_suffix(ext).name
                     for model in OSD_REFERENCES.values() for ext in (".osd", ".ch"))


def prepare_acceptance(send, tmp):
    """Check the server's full request before forwarding it unchanged to the writer."""
    example = call(send, "prepare_swiss_control_example", splitHead=True, acceptanceSetup=True)
    directory = artifact_directory(example, tmp)
    head = split_head_request(directory)
    check_fields(dict(schema="mm.swiss-control-example/1", manifestSha256=head["manifestSha256"],
                      **ASSEMBLY_FLAGS), example, "control example")
    expected = with_linear_limits(split_assembly_request(directory, head))
    expected.update(generateCh=True, toolChangeMm=TOOL_CHANGE)
    compare(expected, example.get("assemblyArguments"), "acceptance request")
    return example["assemblyArguments"]


def checked_link(audit, node, osd_hash, ch_hash):
    links = [row for row in audit["links"] if row["parentId"] == node]
    require(len(links) == 1, f"Expected exactly one audit link for {node}")
    link = links[0]
    check_fields(dict(referencesValid=True, schemaIndex=0), link, node)
    osd = OSD_REFERENCES[node]
    for key, sha in (("osd", osd_hash), ("ch", ch_hash)):
        reference = osd.removesuffix(".osd").replace("/", "\\") + "." + key
        check_fields(dict(reference=reference, status="ok", sha256=sha), link[key], reference)
    return link


def checked_audit_arguments(result):
    args = result["headAuditArguments"]
    check_fields(dict(path=result["xmlPath"], sourceSha256=result["skeleton"]["xmlSha256"]),
                 args, "audit input")
    return args


def check_image_set(hashes):
    records = "".join(f"{n} {hashes['Images/' + n]}\n" for n in IMAGE_NAMES)
    compare(IMAGE_SET, digest(records.encode("ascii")), "acceptance image set")


def check_audited_images(result, audit, axes):
    """Bind all ten audited links to the control inventory before either pair pose is used."""
    check_comparison(audit, [], "image pins")
    files = result["inventory"]["files"]
    compare(21, len(files), "inventory size")
    hashes = {item["path"]: item["sha256"] for item in files}
    check_image_set(hashes)
    handoff = expected_handoff(result)
    compare(dict(handoff, swissHeadAnglesDeg=ANGLES, expectedAxes=axes),
            result["headAuditArguments"], "audit arguments")
    compare(sorted(OSD_REFERENCES), sorted(handoff["requiredBodies"]), "control nodes")
    compare([dict(id=node, status="ok", linkCount=1) for node in handoff["requiredBodies"]],
            audit["requiredBodies"], "required bodies")
    compare(10, len(audit["links"]), "audit links")
    compare(10, len(handoff["expectedImages"]), "image pin count")
    compare(10, len(result["generatedCh"]), "generated CH count")
    generated = {row["model"]: row for row in result["generatedCh"]}
    for pin in handoff["expectedImages"]:
        node = pin["parentId"]
        osd = OSD_REFERENCES[node]
        ch = osd.removesuffix(".osd") + ".ch"
        compare(hashes[osd], pin["sha256"], node + " image pin")
        check_fields(dict(sourceOsdSha256=hashes[osd], sha256=hashes[ch]), generated[ch], ch)
        link = checked_link(audit, node, hashes[osd], hashes[ch])
        compare(pin["schemaPath"], link["schemaPath"], node + " schema path")


def checked_pair_arguments(result, audit, *, allow_legacy=False):
    """Only historical receipts may omit the server's handoff. Never repair a changed request."""
    if isinstance(result, dict) and "controlChPairUnavailable" in result:
        reason = result["controlChPairUnavailable"]
        if reason in ("axis_mismatch", "axis_comparison_missing", "image_set_mismatch"):
            raise ValueError(f"controlChPairUnavailable: {reason}")
        raise ValueError("controlChPairUnavailable: unknown reason")
    expected = pair_arguments(result)
    try:
        checked_audit_arguments(result)
        # A saved reply can repeat the same wrong Design in both the request and all three poses.
        control = json.loads((FIXTURES / "type-a-control/assemble.json").read_bytes())
        axes = with_linear_limits(control)["expectedAxes"]
        # A complete set of files can still describe different axis limits or disabled joints.
        check_axis_comparison(result, True, "assembly", count=9)
        check_fields(dict(schema="mm.machine-files/1", complete=True, linkCount=10, sourceSha256=expected["sourceSha256"]),
                     audit, "audited assembly")
        check_audit_axes(audit, axes)
        check_audited_images(result, audit, axes)
        if allow_legacy and "controlChPairArguments" not in result:
            return expected
        actual = result.get("controlChPairArguments")
        compare(expected, actual, "controlChPairArguments")
        return actual
    except (KeyError, TypeError) as exc:
        raise ValueError("Missing or invalid split-head acceptance data") from exc


def capture(root, server, installation):
    """Use a new private scratch directory. Never rerun anything during replay."""
    root.mkdir()
    tmp, temp = root / "TMP", root / "TEMP"
    tmp.mkdir()
    temp.mkdir()

    def record(filename, tool, **args):
        reply = call(send, tool, **args)
        with (root / filename).open("x", encoding="utf-8") as stream:
            json.dump(reply, stream, indent=2)
        return reply

    with patch.dict(os.environ, TMP=str(tmp), TEMP=str(temp), TMPDIR=str(tmp)):
        with stdio_session(server, installation) as send:
            args = prepare_acceptance(send, tmp)
            result = record("response.json", "assemble_swiss_osd_package", **args)
            audit_args = checked_audit_arguments(result)
            compare(args["expectedAxes"], audit_args["expectedAxes"], "axes")
            audit = record("audit.json", "audit_machine_files", **audit_args)
            record("check-pair.json", "check_ch_pair", **checked_pair_arguments(result, audit))


def check_package(root, result, audit):
    tmp = root / "TMP"
    directory = artifact_directory(result, tmp)
    require(directory.parent == tmp and directory.name.startswith("MachineMakerSwissImages-"),
            "Unexpected assembly directory")
    require(re.fullmatch(r"MM_[a-f0-9]{32}", result["id"]), "Unexpected machine ID")
    name = result["id"] + ".xml"
    compare(str(directory / name), result["xmlPath"], "XML path")
    compare(sorted(["Images", name]), sorted(p.name for p in directory.iterdir()), "package")
    images = directory / "Images"
    require(images.resolve(strict=True) == images and images.is_dir(), "Unexpected Images directory")
    compare(IMAGE_NAMES, sorted(p.name for p in images.iterdir()), "image files")
    files = {path: read_artifact(directory / path) for path in [name] + ["Images/" + n for n in IMAGE_NAMES]}
    hashes = {path: digest(data) for path, data in files.items()}
    compare([dict(path=k, size=len(files[k]), sha256=hashes[k]) for k in sorted(files)],
            sorted(result["inventory"]["files"], key=lambda row: row["path"]), "inventory")
    check_image_set(hashes)
    check_fields(dict(machineCoreVerified=True, xmlSha256=hashes[name],
                      manifestSha256=CONTROL_MANIFEST), result["skeleton"], "skeleton")
    compare(hashes[name], audit["sourceSha256"], "audited XML")
    xml = ET.fromstring(files[name])
    compare(["X1(0) Z1(-100) Z2(0)"],
            [n.get("DefaultValue") for n in xml.findall("SCType/ToolChangeMachineState")], "tool change")
    bindings = [(node.tag, image.get("DefaultValue"), image.get("CHFileName"))
                for node in xml.iter() for image in node.findall("ImageFile")]
    expected = []
    generated = []
    for node, osd in OSD_REFERENCES.items():
        ch = osd.removesuffix(".osd") + ".ch"
        expected.append((node, osd.replace("/", "\\"), ch.replace("/", "\\")))
        stats = check_hull_records(files[osd], files[ch])
        compare(64, stats["Hulls"], node)
        geometry = {key.lower(): value for key, value in stats.items()}
        generated.append(dict(model=ch, sourceOsdSha256=hashes[osd], sha256=hashes[ch], geometry=geometry))
        link = checked_link(audit, node, hashes[osd], hashes[ch])
        for key, path in (("ch", ch), ("osd", osd)):
            compare(len(files[path]), link[key]["byteCount"], path)
        compare(geometry, link["ch"]["hullData"], ch)
    compare(sorted(expected), sorted(bindings), "XML bindings")
    compare(sorted(generated, key=lambda row: row["model"]),
            sorted(result["generatedCh"], key=lambda row: row["model"]), "generated CH")
    return files[name]


def verify(root, result, audit, pair):
    check_fields(dict(schema="mm.swiss-osd-assembly/1", template=TEMPLATE, units="mm",
                      toolChangeMm=TOOL_CHANGE, diagnostics=[]), result, "assembly")
    check_fields(dict(branchActivityChecked=False, shapeMatchChecked=False,
                      motionChecked=False, collisionsChecked=False), audit, "audit")
    checked_pair_arguments(result, audit, allow_legacy=True)
    data = check_package(root, result, audit)
    axes = result["headAuditArguments"]["expectedAxes"]  # Pinned by checked_pair_arguments above.
    check_linear_xml(data, axes)
    chains = result["skeleton"]["kinematicChains"]
    check_kinematic_chains(data, chains, include_y2=True)
    check_relative_travel(chains)
    check_pair(result, pair)


def replay(root):
    verify(root, *(json.loads(read_artifact(root / filename))
                   for filename in ("response.json", "audit.json", "check-pair.json")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="saved run or new directory for --server")
    parser.add_argument("--server", type=Path, help="record via MCP DLL and native generators")
    parser.add_argument("--installation", type=Path, help="matching MachineMaker home for --server")
    options = parser.parse_args()
    if bool(options.server) != bool(options.installation):
        parser.error("--server and --installation must be supplied together")
    folder = options.directory.resolve()
    if options.server:
        capture(folder, options.server.resolve(strict=True), options.installation.resolve(strict=True))
    replay(folder)
    print("OK: 10 OSD, 10 CH, 640 hulls, X1/Y2 separated at 7 mm and overlapping at 10 mm (static)")
