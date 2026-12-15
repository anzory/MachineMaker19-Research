"""Explicit native capture for the reversed, synthetic 30-degree customHead only."""
import argparse
import os
import re
from pathlib import Path
from unittest.mock import patch

from verify_exchange import stdio_session
from verify_layout import compare
from verify_swiss_custom_head import check_saved_head, expected_pins, prepare_custom_head
from verify_swiss_osd_assembly import (
    ASSEMBLE, TEMPLATE, artifact_directory, check_axis_comparison, check_comparison, check_fields, digest, read_artifact,
)
from verify_swiss_osd_draft import check_kinematic_chains
from verify_swiss_osd_package import call, require
from verify_swiss_split_ch import TOOL_CHANGE, check_package
from verify_swiss_split_machine import check_audit_axes, check_linear_xml, check_relative_travel


ANGLES = [0, 30, 90]


def checked_arguments(root, request, images, result):
    check_fields(dict(schema="mm.swiss-osd-assembly/1", template=TEMPLATE, units="mm",
                      manifestSha256=request["manifestSha256"], toolChangeMm=TOOL_CHANGE, diagnostics=[]),
                 result, "custom assembly")
    check_axis_comparison(result, True, "assembly", count=9)
    require("controlChPairArguments" not in result, "45.25 degree control pair is not applicable")
    tmp = root / "TMP"
    directory = artifact_directory(result, tmp)
    require(directory.parent == tmp and directory.name.startswith("MachineMakerSwissImages-"), "Unexpected output")
    require(re.fullmatch(r"MM_[a-f0-9]{32}", result["id"]), "Unexpected machine ID")
    xml = directory / (result["id"] + ".xml")
    compare(str(xml), result["xmlPath"], "XML path")
    xml_hash = digest(read_artifact(xml))
    compare(xml_hash, result["skeleton"]["xmlSha256"], "saved XML")
    pins = expected_pins(request, images)
    args = result["headAuditArguments"]
    order = args["requiredBodies"]
    compare(sorted(pins), sorted(order), "all ten bodies")
    compare(dict(path=str(xml), sourceSha256=xml_hash, requiredBodies=order,
                 expectedImages=[pins[node] for node in order], expectedAxes=request["expectedAxes"],
                 swissHeadAnglesDeg=ANGLES), args, "independent audit arguments")
    return args


def verify(root, server, installation):
    root.mkdir()
    request, images = prepare_custom_head(server, root)
    tmp = root / "TMP"
    with patch.dict(os.environ, TMP=str(tmp), TMPDIR=str(tmp), TEMP=str(root / "TEMP")):
        with stdio_session(server, installation) as send:
            result = call(send, ASSEMBLE, **request)
        args = checked_arguments(root, request, images, result)
        with stdio_session(server, root / "absent") as send:
            audit = check_saved_head(send, images, args)
    check_fields(dict(schema="mm.machine-files/1", complete=True, linkCount=10, motionChecked=False,
                      collisionsChecked=False, branchActivityChecked=False, shapeMatchChecked=False), audit, "audit")
    check_comparison(audit, [], "all ten images")
    axes = request["expectedAxes"]
    check_audit_axes(audit, axes, angles=ANGLES)
    # Same localized models as the original split control. Only order and B Home differ.
    data = check_package(root, result, audit)
    check_linear_xml(data, axes)
    chains = result["skeleton"]["kinematicChains"]
    check_kinematic_chains(data, chains, include_y2=True)
    check_relative_travel(chains)
    return result["xmlPath"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new scratch directory, retained after capture")
    parser.add_argument("--server", required=True, type=Path, help="development MCP DLL")
    parser.add_argument("--installation", required=True, type=Path, help="MachineMaker home matching MM_CAM_EXE")
    options = parser.parse_args()
    path = verify(options.directory.resolve(), options.server.resolve(strict=True),
                  options.installation.resolve(strict=True))
    print(f"Static customHead checks passed: 10 OSD, 10 CH, 9 axes and B at 0/30/90 degrees. XML: {path}")
