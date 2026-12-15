"""Round-trip two synthetic STEP visuals through the Swiss serializer in a fresh host."""
import argparse
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
from uuid import UUID
import xml.etree.ElementTree as ET

from swiss_pair_images import CASES, prepare
from verify_base_points import saved_points
from verify_milling_worker import split_pose
from verify_swiss_local_reference import fixture_setup
from verify_swiss_manual_b_mcp import CENTER, FIXTURES, IDENTITY, check_matrix
from verify_swiss_placements_mcp import check_point, transform_point


PROBE = Path(__file__).resolve().with_name("Probe-GenericLayouts.ps1")
PARENTS = {"AxisX1": "Schema/AxisY1/AxisX1", "AxisB": "Schema/AxisY1/AxisX1/AxisB"}
NODE_IMAGE_PATHS = {
    "Base": ("Schema", "Schema"),
    "X2": ("AxisX2", "Schema/AxisX2"),
    "Y1": ("AxisY1", "Schema/AxisY1"),
    "Y2": ("AxisY2", "Schema/AxisY2"),
    "Z1": ("AxisZ1", "Schema/AxisZ1"),
    "Z2": ("AxisZ2", "Schema/AxisX2/AxisZ2"),
}


def run_core(version, root, *, angle_precision=False, dimension_precision=False, fixed_probe=False,
             facet_dimensions=None, image_stages=False, holder_stages=False, holder_profile=None):
    if facet_dimensions is not None and (angle_precision or dimension_precision or fixed_probe
                                         or facet_dimensions not in range(4)):
        raise ValueError("Select one Swiss facet dimension profile for a separate run")
    if holder_profile is not None and (type(holder_profile) is not int or holder_profile not in range(3)
                                       or not holder_stages or facet_dimensions is None):
        raise ValueError("Select a Swiss holder profile (0, 1 or 2) with holder stages and facet dimensions")
    install = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    # The host provides this path to the template reader, without starting sc.exe.
    cam = Path(os.environ["ProgramFiles"]) / f"Sprut Technology/SprutCAM {version}/Bin64/sc.exe"
    scratch = root / "host temp"
    scratch.mkdir()
    env = dict(os.environ, TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
    subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File", PROBE,
                    "-MachineMaker", install, "-CamExe", cam, "-SwissPairFolder", root,
                    *(["-SwissAnglePrecision"] if angle_precision else []),
                    *(["-SwissFixedProbe"] if fixed_probe else []),
                    *(["-SwissImageStages"] if image_stages else []),
                    *(["-SwissHolderStages"] if holder_stages else []),
                    *(["-SwissHolderProfile", str(holder_profile)] if holder_profile is not None else []),
                    *(["-SwissFacetDimensions", str(facet_dimensions)] if facet_dimensions is not None else []),
                    *(["-SwissDimensionPrecision"] if dimension_precision else [])],
                   env=env, cwd=root, creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=90)


def check_schema(path, angle, design, seen, center=CENTER, *, spindles=False, node_roles=()):
    effective, saved_center = fixture_setup(path, angle, design, center)
    machine, = ET.parse(path).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    guid = UUID(machine.find("GUID").attrib["DefaultValue"])
    if not guid.int or guid in seen or machine.get("ID") != path.stem:
        raise ValueError(f"{path}: invalid machine identity")
    seen.add(guid)
    joint = machine.find("MachineStateParameters/AxisBPos")
    if [float(joint.find(k).attrib["DefaultValue"]) for k in ("Min", "Max")] != [0, 90]:
        raise ValueError(f"{path}: unexpected joint limits")
    dimensions = machine.find("MachineDimensions/BAxis")
    if dimensions.find("Enabled").get("DefaultValue") != "True":
        raise ValueError(f"{path}: expected enabled BAxis dimensions")
    parents = dict(PARENTS)
    if spindles:
        parents.update(AxisC1="Schema/AxisZ1/AxisC1", AxisC2="Schema/AxisX2/AxisZ2/AxisC2")
    for role in node_roles:
        parent, xpath = NODE_IMAGE_PATHS[role]
        parents["Base" if role == "Base" else parent] = xpath
    if len(machine.findall(".//ImageFile")) != len(parents):
        raise ValueError(f"{path}: expected exactly {len(parents)} direct images")
    for parent, xpath in parents.items():
        link, = machine.findall(f"{xpath}/ImageFile")
        if link.get("DefaultValue") != f"Images\\{parent}.osd":
            raise ValueError(f"{path}: wrong image on {parent}")
    expected = {path, path.parent / "Images"} | {path.parent / "Images" / f"{p}.osd" for p in parents}
    if set(path.parent.rglob("*")) != expected:
        raise ValueError(f"{path}: unexpected file set")
    return effective, saved_center


def check_reverse(parent, vertices, to_x1, effective):
    # Independent control by @anzory in Research PR 1, issuecomment-7704037538.
    if parent == "AxisB":
        start, end = vertices[11, 22, 33], vertices[16, 22, 33]
        check_point(start, (-28, 19, -26), "A in AxisB")
        target = {0: (-13.5, -6.25, 65.75), 45: (-13.5, -31.613961, 70.984019),
                  90: (-13.5, -53.25, 56.75)}[effective]
        edge = {0: (0, 5, 0), 90: (0, 0, 5)}.get(effective)
    else:
        start, end = vertices[-14, 9, 44], vertices[-14, 9, 55]
        check_point(end, (-0.5, -31.25, 87.75), "B in AxisX1")
        target, edge = (-0.5, -31.25, 76.75), (0, 0, 11)
    a, b = transform_point(to_x1, start), transform_point(to_x1, end)
    check_point(tuple(round(v, 6) for v in a), target, "edge start in X1")
    if edge is not None:
        check_point(tuple(y-x for x, y in zip(a, b, strict=True)), edge, "edge direction in X1")


def check_outputs(version, root, inputs, expected, reverse):
    output = root / "schemes"
    poses = json.loads((output / "poses.json").read_text(encoding="utf-8-sig"))
    controls = json.loads((FIXTURES / f"v{version}" / "poses.json").read_text(encoding="utf-8-sig"))
    seen, baseline = set(), {}
    count = changed = 0
    max_error = max_matrix = 0
    for (angle, design), pose in zip(CASES, poses, strict=True):
        key = f"I{angle}_D{design}"
        path = output / key / f"Swiss_{key}.xml"
        check_schema(path, angle, design, seen)
        if (pose["Initial"] != angle or pose["Design"] != design or pose["Parent"] != "X1"
                or pose["Template"] != "Type A (X2 - Y)" or Path(pose["File"]) != path
                or pose["X1TurnNumbers"] != [7] or pose["BTools1Numbers"] != [11]
                or pose["BTools2Numbers"] or pose["Thickness"] != 10):
            raise ValueError(f"{path}: restored angle, parent or tool blocks changed")
        control, = [c for c in controls if c["Initial"] == angle and c["Design"] == design]
        for key in ("AxisB", "Lathe7", "Axial11"):
            check_matrix(pose[key], control[key], f"{path} {key}")

        for parent, original in inputs.items():
            saved = (path.parent / "Images" / f"{parent}.osd").read_bytes()
            body, matrix, start = split_pose(original)
            body_after, actual, offset = split_pose(saved)
            if (start is None or offset != start or body != body_after
                    or baseline.setdefault(parent, saved) != saved):
                raise ValueError(f"{path}: geometry or angle-dependent image changed on {parent}")
            check_matrix(actual, matrix, f"{path} local image {parent}")
            max_matrix = max(max_matrix, *(abs(x-y) for x, y in zip(actual, matrix, strict=True)))
            changed += int(original != saved)
            # STEP preview sorts the distinct original vertices, not the rotated points.
            neutral = bytearray(saved)
            struct.pack_into("<16d", neutral, offset, *IDENTITY)
            local = saved_points(saved, [])
            by_vertex = dict(zip(saved_points(bytes(neutral), []), local, strict=True))
            to_x1 = IDENTITY if parent == "AxisX1" else pose["AxisB"]
            if reverse:
                check_reverse(parent, by_vertex, to_x1, angle-design)
            for vertex, wanted in zip(sorted(by_vertex), expected[angle, design][parent], strict=True):
                actual_point = transform_point(to_x1, by_vertex[vertex])
                check_point(actual_point, wanted, f"{path} {parent} in X1")
                max_error = max(max_error, *(abs(x-y) for x, y in zip(actual_point, wanted, strict=True)))
                count += 1
    return count, changed, max_matrix, max_error


def verify(server, version, root, reverse):
    expected = prepare(server, version, root, reverse)
    inputs = {parent: (root / "inputs" / f"{parent}.osd").read_bytes() for parent in PARENTS}
    run_core(version, root)
    if any((root / "inputs" / f"{p}.osd").read_bytes() != data for p, data in inputs.items()):
        raise ValueError("The host changed an input image")
    count, changed, max_matrix, max_error = check_outputs(version, root, inputs, expected, reverse)
    print(version, "reversed" if reverse else "normal", count, "X1 points,", changed,
          "of", len(CASES)*len(inputs), "OSD files changed, max matrix delta", max_matrix,
          "max X1 error", max_error, "mm")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=["19", "20"])
    args = parser.parse_args()
    for reverse in (False, True):
        with TemporaryDirectory(prefix="mm-swiss-pair-") as temp:
            verify(args.server.resolve(strict=True), args.version, Path(temp).resolve(), reverse)
