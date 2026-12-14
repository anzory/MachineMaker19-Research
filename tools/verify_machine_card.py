"""Exercise MachineCore card serialization on temporary synthetic fixed-axis drafts."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copytree
import struct
import subprocess
from tempfile import TemporaryDirectory
from uuid import UUID
import xml.etree.ElementTree as ET

from verify_base_points import EXAMPLE, SLIDE, tetrahedron
from verify_fixed_empty import EMPTY
from verify_fixed_images import check_xml
from verify_fixed_transfer import inspect, snapshot


def bitmap():
    """A 16 by 16, 24-bit RGB test pattern with an uncompressed BMP header."""
    pixels = bytes(value for y in range(16) for x in range(16) for value in (x*16, y*16, 128))
    header = struct.pack("<2sIHHI", b"BM", 54+len(pixels), 0, 0, 54)
    info = struct.pack("<IiiHHIIiiII", 40, 16, 16, 1, 24, 0, len(pixels), 0, 0, 0, 0)
    return header + info + pixels


def check_output(folder, report, hashes, children, mode, restored, editor=None):
    fields = mode != "Control" and not (restored and mode == "Fresh")
    has_bitmap = fields and mode != "Fields" and not (restored and mode == "Reference")
    xml, = folder.glob("*.xml")
    machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    if (report["nodes"] != 7 or report["axesCount"] != 6 or report["id"] != xml.stem
            or machine.get("ID") != xml.stem or machine.find("Name").get("DefaultValue") != xml.stem
            or machine.get("Caption") != "MM09 card test"
            or machine.find("GUID").get("DefaultValue") != report["guid"]):
        raise ValueError("Unexpected identity or node count")
    for key, value in (("Image", "Preview.bmp"), ("Group", "Milling")):
        nodes = machine.findall(key)
        if (len(nodes) != int(fields) or report["card"][key] != (value if fields else None)
                or any(n.attrib != {"DefaultValue": value} or n.text or len(n) for n in nodes)):
            raise ValueError(f"{key} in XML or MachineCollectionItem")
    full = fields and not mode.startswith("Selective")
    for key in ("ToolChangeMachineState", "Developer"):
        nodes = machine.findall(key)
        expected = {"DefaultValue": "MM09-test"} if key == "Developer" and mode == "FullMarked" else {}
        if len(nodes) != int(full) or any(n.attrib != expected or n.text or len(n) for n in nodes):
            raise ValueError(f"Unexpected {key}")
    icon = machine.find("Schema").get("ImageFile")
    if not icon or not icon.endswith("Mill_3Axis_ico.bmp"):
        raise ValueError("Schema icon changed")
    # check_xml removes the verified Fixed children before checking the template.
    if check_xml(deepcopy(machine), children, {"X"}) != {"Base": [], "X": [], "Y": [], "Z": [400]}:
        raise ValueError("Unexpected static transformations")
    actual = snapshot(folder)
    del actual[xml.name]
    expected = dict(hashes)
    if has_bitmap:
        expected["Preview.bmp"] = sha256(bitmap()).hexdigest()
    if actual != expected:
        raise ValueError(f"Image hashes differ in {folder.name}: {actual}")
    version_nodes = machine.findall(".//SCType[@ID='MachineMakerVersion']")
    if mode == "SelectiveEditor":
        entry, = machine.findall("SCType[@ID='MachineMakerVersion']")
        if (version_nodes != [entry] or entry.get("Type") != "String" or entry.get("Enabled") != "False"
                or entry.get("DefaultValue") != editor["bundleVersion"]
                or entry.get("IsNightBuildVersion") != str(editor["isNightBuildVersion"])):
            raise ValueError(f"Unexpected version attributes {entry.attrib}")
        machine.remove(entry)
    elif version_nodes:
        raise ValueError("Unexpected version in control")
    # Compare the entire machine subtree with the matching control pass.
    # Only generated identities and the individually checked metadata may differ.
    machine.set("ID", "test")
    machine.find("Name").set("DefaultValue", "test")
    machine.find("GUID").set("DefaultValue", "test")
    keys = {"MechanismGuid", *("GenericMachine_Node_" + suffix
                              for suffix in ("", "Enclosure", "AxisZ", "AxisY", "AxisX"))}
    ids = {}
    for node in machine.iter("SCType"):
        key = node.get("ID")
        if key in keys:
            if key in ids or node.get("Type") != "String":
                raise ValueError("Invalid generated ID field")
            ids[key] = UUID(node.get("DefaultValue"))
            node.set("DefaultValue", key)
    if len(set(ids.values())) != len(keys):
        raise ValueError("Unexpected internal GUIDs")
    for tag in ("Image", "Group", "Developer", "ToolChangeMachineState"):
        for node in machine.findall(tag):
            machine.remove(node)
    return ET.canonicalize(ET.tostring(machine, encoding="unicode"), strip_text=True), ids


def verify(server, installation, cam_exe, keep_selective=None, editor=None):
    job, plan, _ = inspect(EXAMPLE / "fixed-x-mcp20")
    children = [key for key in plan if key != "X"]
    hashes = {p: h for p, h in job["hashes"].items() if p.endswith(".osd")}
    probe = Path(__file__).with_name("Probe-FixedImages.ps1").resolve()
    modes = ("Control", "Fields", "Fresh", "Reference", "Full", "Selective", "FullMarked", "SelectiveMarked")
    if editor is not None:
        modes = ("Selective", "SelectiveEditor")
    for mode in modes:
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            inputs = {"Slide": tetrahedron(SLIDE), "Head": EMPTY}
            for key, data in inputs.items():
                (root / f"{key}.osd").write_bytes(data)
            for row in plan.values():
                row["sha256"] = sha256(inputs[row["source"]]).hexdigest()
            (root / "cases.json").write_text(json.dumps(plan), encoding="utf-8")
            if mode not in ("Control", "Fields"):
                (root / "Preview.bmp").write_bytes(bitmap())
            original = snapshot(root)
            result = subprocess.run(["pwsh", "-NoProfile", "-File", str(probe), "-Server", str(server),
                                     "-MachineMaker", str(installation), "-CamExe", str(cam_exe),
                                     "-CaseRoot", temp, "-OccurrencePlan", "-CardCase", mode],
                                    cwd=root, env=dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp),
                                    capture_output=True, timeout=90)
            if result.returncode:
                raise ValueError(result.stderr.decode("utf-8", "replace")[-950:])
            first, second = json.loads(result.stdout.decode("utf-8-sig"))
            if not all(first[k] == second[k] for k in ("id", "guid")):
                raise ValueError("Identity changed")
            start, = root.glob("MM09_*")
            before = check_output(start, first, hashes, children, mode, False, editor)
            after = check_output(root / "restored", second, hashes, children, mode, True, editor)
            if before != after:
                raise ValueError(f"{mode}: XML outside the card changed after reload")
            if mode == modes[0]:
                control = before[0]
            elif before[0] != control:
                raise ValueError(f"{mode}: XML outside the card changed")
            if any(sha256((root / p).read_bytes()).hexdigest() != h for p, h in original.items()):
                raise ValueError("Input changed")
            if mode == "Selective" and keep_selective is not None:
                copytree(start, keep_selective)
                if snapshot(keep_selective) != snapshot(start):
                    raise ValueError("Selective copy differs")
            print(f"{mode}: XML, MachineCollectionItem, BMP, identity, tree and three OSD hashes verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--keep-selective", type=Path, help="New folder for the first Selective draft")
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)),
           keep_selective=args.keep_selective)
