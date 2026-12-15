"""Verify Swiss holder state and facet placements through MachineCore."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from swiss_facet_inputs import DEFAULT_BRANCHES, DIMENSIONS, SPLITS, prepare
from verify_layout import compare
from verify_step_import_mcp import VERSIONS
from verify_swiss_dimension_precision import frame_error
from verify_swiss_facet_core import check_inputs, check_stages, preview_groups
from verify_swiss_facet_dimensions_core import check_images, check_pose
from verify_swiss_manual_b_mcp import FIXTURES
from verify_swiss_pair_core import run_core


def check_holder_stages(stages, positions=((1, 2, 3), (1, 2, 3)), loaded=None):
    model = "Assets.Scripts.Model"
    slots = (("X1TurnBlockNode", 7), ("BTools1BlockNode", 11))
    expected = {}
    for stage in ("Before", "AfterMachine", "AfterLoad"):
        points = loaded if loaded is not None and stage == "AfterLoad" else positions
        holders = [
            dict(Block=block, N=number, ToolNumber=-1, Type=f"{model}.MachineNodeType.ToolHolderNode",
                 ParentMatches=True, ConnectionType="Fixed", X=float(x), Y=float(y), Z=float(z), Enabled=True)
            for (block, number), (x, y, z) in zip(slots, points, strict=True)
        ]
        blocks = [
            dict(Block=block, Type=f"{model}.MachineNodeType.ToolsBlockNode",
                 Enabled=stage != "AfterLoad" and count > 0,
                 ParentName=parent, ParentType=f"{model}.MachineNode", ParentAddress=parent,
                 ChildCount=count, ToolsBlockReferenceCount=1)
            for block, parent, count in (("X1TurnBlockNode", "X1", 1),
                                         ("BTools1BlockNode", "B", 1),
                                         ("BTools2BlockNode", "B", 0))
        ]
        expected[stage] = dict(SocketNodesCount=0, ToolWorkpieceSocketsDataCount=0,
                               AllToolWorkpieceDataCount=0, ToolsBlockNodesCount=6,
                               Blocks=blocks, Holders=holders)
    compare(expected, stages, "$.HolderStages")


def check_xml_holders(path):
    machine, = ET.parse(path).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    for group, number in (("LatheTools", "7"), ("AxialTools", "11")):
        holder, = machine.findall(f"MachineDimensions/{group}/Tool1")
        enabled, = holder.findall("Enabled")
        socket, = holder.findall("N")
        if enabled.get("DefaultValue") != "True" or socket.get("DefaultValue") != number:
            raise ValueError(f"{path}: expected enabled {group}/Tool1 with N={number}")


def verify(server, version, root):
    controls = json.loads((FIXTURES / f"v{version}" / "poses.json").read_text(encoding="utf-8-sig"))
    zero, = [pose for pose in controls if pose["Initial"] == pose["Design"] == 0]
    center, thickness, angles = DIMENSIONS[0][:3]
    pins, saved_pins = SPLITS[DEFAULT_BRANCHES]
    inputs, occurrences, previews = prepare(
        server, version, root, cases=(angles,), center=center, thickness=thickness,
        branches=DEFAULT_BRANCHES, pins=pins,
    )
    expected = preview_groups(occurrences, previews[angles], DEFAULT_BRANCHES)
    check_inputs(root, inputs, pins=pins)
    run_core(version, root, facet_dimensions=0, image_stages=True, holder_stages=True)
    check_inputs(root, inputs, pins=pins)

    output = root / "schemes"
    pose, = json.loads((output / "poses.json").read_text(encoding="utf-8-sig"))
    path = check_pose(pose, angles, center, thickness, output, set())
    check_xml_holders(path)
    error = frame_error(pose, zero, center)
    if error > 1e-8:
        raise ValueError(f"{path}: AxisB or socket matrix error {error}")
    hashes, x1_error = check_images(path, pose["AxisB"], inputs, expected, saved_pins)
    check_stages(pose, pins, saved_pins)
    check_holder_stages(pose["HolderStages"])
    for parent, sha in hashes.items():
        print(version, parent, "input", pins[parent], "saved", sha)
    print(version, "108 ordered X1 coordinates, max X1 error", x1_error, "mm, max reloaded frame error", error)
    print(version, "3 holder stages verified for holders 7 and 11")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=VERSIONS)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-holder-state-") as directory:
        verify(args.server.resolve(strict=True), args.version, Path(directory).resolve())
