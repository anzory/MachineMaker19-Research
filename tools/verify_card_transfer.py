"""Read the pinned selective card on Windows, with and without its adjacent BMP."""
import argparse
from hashlib import sha256
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from verify_fixed_images import check_xml
from verify_fixed_transfer import EXAMPLE, inspect, read_copy, snapshot
from verify_machine_card import bitmap


ID = "MM09_74a7de81859d4a98aaa3aa77e303a66b"
GUID = "{db9f916e-b796-48fb-bc1e-0f2b0a8ee281}"
XML_SHA = "0144a87476294531276da50a70aeb76c26e098ba2cd279a496e4d875173a739a"


def verify(server, installation, cam):
    reference, plan, error = inspect(EXAMPLE / "fixed-x-mcp20")
    hashes = {p: h for p, h in reference["hashes"].items() if p.endswith(".osd")}
    hashes[ID + ".xml"] = XML_SHA
    hashes["Preview.bmp"] = sha256(bitmap()).hexdigest()
    fixture = EXAMPLE / "card-selective20"
    if snapshot(fixture) != hashes:
        raise ValueError("Unexpected card fixture")
    # Lock only a private source. The original workspace remains accessible.
    with TemporaryDirectory() as temp:
        source = copytree(fixture, Path(temp) / "source")
        if snapshot(source) != hashes:
            raise ValueError("Private source differs")
        machine, = ET.parse(source / (ID + ".xml")).getroot().findall("SCType[@Type='AbstractMachine']")
        if machine.get("ID") != ID or machine.get("Caption") != "MM09 card test":
            raise ValueError("Unexpected identity")
        for key, value in (("GUID", GUID), ("Name", ID), ("Image", "Preview.bmp"), ("Group", "Milling")):
            node, = machine.findall(key)
            if node.attrib != {"DefaultValue": value}:
                raise ValueError(f"Unexpected {key}")
        if machine.findall("ToolChangeMachineState") or machine.findall("Developer"):
            raise ValueError("Unrequested metadata")
        children = [k for k in plan if k != "X"]
        if check_xml(machine, children, {"X"}) != {"Base": [], "X": [], "Y": [], "Z": [400]}:
            raise ValueError("Unexpected static transformations")
        for present in (True, False):
            job = dict(id=ID, guid=GUID, hashes=hashes, bitmapPresent=present)
            read_copy(server, source, job, plan, error, "20", f"copy BMP={present}", installation, cam)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("server", "installation", "cam"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in (args.server, args.installation, args.cam)))
