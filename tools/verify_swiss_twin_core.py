"""Check Swiss Fixed retention and native grouping on private, generated Twin inputs."""
import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from swiss_twin_images import prepare_twin
from verify_milling_worker import split_pose
from verify_swiss_angle_precision import frame_error
from verify_swiss_grouped_mcp import check_sections
from verify_swiss_manual_b_mcp import FIXTURES, check_matrix
from verify_swiss_pair_core import check_schema, run_core


PINS = {
    "19": "e08f4e42c557abc2c617a7528f4bf90f1253f0b0491643ff55a94725a7750464",
    "20": "6900fe005708f90c386913ada85b12996ca0535198179a02aa8deb219fe21a00",
}
PARENTS = ("X1", "B")


def group(version, root, target):
    install = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    path = install / "OSDMaker/bin/OSDMaker.dll"
    if sha256(path.read_bytes()).hexdigest() != PINS[version]:
        raise ValueError("Unverified OSDMaker build")
    objects = [dict(Name=f"Axis{role}.osd", Objects=[
        str(root / "inputs" / f"{role}_{index}.osd") for index in (1, 2)]) for role in PARENTS]
    request = json.dumps(dict(dir=str(target), objects=objects), ensure_ascii=False)
    library = ctypes.WinDLL(str(path), winmode=0x100 | 0x800)
    library.Initialize.argtypes = [ctypes.c_int]
    library.Initialize.restype = library.Finalize.restype = None
    library.MergeOSDFiles.argtypes = [ctypes.c_wchar_p]
    library.MergeOSDFiles.restype = ctypes.c_int
    library.Initialize(0)
    try:
        if not library.MergeOSDFiles(request):
            raise ValueError("Native grouping failed")
    finally:
        library.Finalize()


def read_poses(root, zero, cases):
    rows = json.loads((root / "schemes/poses.json").read_text(encoding="utf-8-sig"))
    for angles, row in zip(cases, rows, strict=True):
        path = Path(row["File"]).resolve(strict=True)
        if (not path.is_relative_to(root / "schemes") or row["Template"] != "Type A (X2 - Y)"
                or row["Parent"] != "X1" or (row["Initial"], row["Design"]) != angles
                or row["X1TurnNumbers"] != [7] or row["BTools1Numbers"] != [11]
                or row["BTools2Numbers"] or row["Thickness"] != 10 or frame_error(row, zero, angles) > 1e-8):
            raise ValueError("Unexpected Swiss template, pose or socket")
        yield path, row


def verify(server, version, root, order):
    entries = prepare_twin(server, version, root, order)
    controls = json.loads((FIXTURES / f"v{version}/poses.json").read_text(encoding="utf-8-sig"))
    zero, = [c for c in controls if c["Initial"] == c["Design"] == 0]
    originals = {name: (root / "inputs" / f"{name}.osd").read_bytes() for name in entries}
    run_core(version, root, fixed_probe=True)
    for path, row in read_poses(root, zero, ((0, 0), (45.25, 12.5))):
        if row["FixedReport"] != dict(
                TemplateNodes=10, Before=14, After=10, Roles=["Unknown"] * 4, Parents=["X1", "X1", "B", "B"],
                ImagesBefore=["X1_1.osd", "X1_2.osd", "B_1.osd", "B_2.osd"], ImagesAfter=[], XmlReferences=0):
            raise ValueError("Unexpected Fixed round-trip")
        tree = ET.parse(path)
        if tree.findall(".//ImageFile") or tree.find("./SCType/Schema/AxisY1/AxisX1/AxisB") is None:
            raise ValueError("Unexpected Swiss XML hierarchy")

    grouped = root / "grouped"
    target = grouped / "inputs"
    target.mkdir(parents=True)
    group(version, root, target)
    for stem, data in originals.items():
        if (root / "inputs" / f"{stem}.osd").read_bytes() != data:
            raise ValueError("Changed source OSD")
    images = {}
    for role in PARENTS:
        data = (target / f"Axis{role}.osd").read_bytes()
        if len(data) != {"19": 769, "20": 6871}[version]:
            raise ValueError("Unexpected merged length")
        sources = [originals[f"{role}_{i}"] for i in (1, 2)]
        check_sections(data, sources, native=True)
        body, matrix, _ = split_pose(data)
        for source in sources:
            check_matrix(matrix, split_pose(source)[1], f"native {role} grouping")
        images[role] = body, matrix

    run_core(version, grouped)
    seen = set()
    for path, row in read_poses(grouped, zero, ((0, 0), (45, 0), (90, 0), (45, 45), (90, 90))):
        check_schema(path, row["Initial"], row["Design"], seen)
        for role, (before, matrix) in images.items():
            body, actual, _ = split_pose((path.parent / "Images" / f"Axis{role}.osd").read_bytes())
            if body != before:
                raise ValueError(f"{role}: MachineCore changed merged records")
            check_matrix(actual, matrix, f"saved {role} grouping")
    print(version, order, "Fixed 10 -> 14 -> 10, no ImageFile. Native merge and five Swiss readbacks verified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=PINS)
    options = parser.parse_args()
    for order in ("CD", "DC"):
        with TemporaryDirectory(prefix="mm-twin-core-") as temp:
            verify(options.server.resolve(strict=True), options.version, Path(temp).resolve(), order)
