"""Relocate synthetic fixed-axis drafts and verify the copies under Windows."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import copytree, ignore_patterns
from stat import FILE_ATTRIBUTE_REPARSE_POINT
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from verify_base_points import EXAMPLE, SLIDE, TOLERANCE, compare_points, load, tetrahedron
from verify_fixed_empty import EMPTY
from verify_fixed_images import check_sibling_rejections, check_xml
from verify_milling_worker import check_image, split_pose


def snapshot(folder):
    files = {}
    for item in folder.rglob("*"):
        if item.is_symlink() or getattr(item.lstat(), "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Unexpected link")
        if item.is_file():
            files[item.relative_to(folder).as_posix()] = sha256(item.read_bytes()).hexdigest()
    return files


def inspect(folder):
    hashes = snapshot(folder)
    xml, = folder.glob("*.xml")
    if not re.fullmatch(r"MM_[a-f0-9]{32}", xml.stem):
        raise ValueError("Expected a private synthetic draft")
    machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    guid = machine.find("GUID").attrib["DefaultValue"]
    if machine.get("ID") != xml.stem or machine.find("Name").get("DefaultValue") != xml.stem:
        raise ValueError("Wrong identity")
    poses = {p["nodeId"]: p["matrixRowMajor"] for p in load(EXAMPLE / "poses.json")["placements"]}
    routes = load(EXAMPLE / "fixed-example.json")["expected"]
    children = [r["fixedId"] for r in routes if r["fixedId"]]
    chains = check_xml(machine, children, {"X"})
    plan = {}
    error = 0
    for route in routes:
        key = route["fixedId"] or "X"
        expected = poses[route["nodeId"]]
        data = (folder / f"Images/{key}.osd").read_bytes()
        source = EMPTY if key == "X" else tetrahedron(SLIDE)
        if not check_image(data, split_pose(source)[0], expected):
            raise ValueError("Missing explicit matrix")
        if key != "X":
            delta, _ = compare_points(data, chains["X"], "X", SLIDE, expected)
            error = max(error, delta)
        plan[key] = dict(source="Head" if key == "X" else "Slide", matrix=expected)
    if set(hashes) != {xml.name, *(f"Images/{key}.osd" for key in plan)}:
        raise ValueError("Expected four private fixture files")
    return dict(id=xml.stem, guid=guid, hashes=hashes), plan, error


def read_copy(server, source, job, plan, error, version, reader, installation, cam):
    probe = Path(__file__).with_name("Probe-FixedImages.ps1").resolve()
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        expected = job["hashes"].copy()
        omit = job.get("bitmapPresent") is False
        if omit:
            del expected["Preview.bmp"]
        copy = copytree(source, root / "Копия станка", ignore=ignore_patterns("Preview.bmp") if omit else None)
        if snapshot(copy) != expected:
            raise ValueError("Transfer changed a file")
        if "bitmapPresent" not in job and inspect(copy) != (job, plan, error):
            raise ValueError("Transferred draft differs from source")
        (root / "cases.json").write_text(json.dumps(plan), encoding="utf-8")
        (root / "transfer.json").write_text(json.dumps(dict(job, source=str(source))), encoding="utf-8")
        result = subprocess.run(["pwsh", "-NoProfile", "-File", str(probe), "-Server", str(server),
                                 "-MachineMaker", str(installation), "-CamExe", str(cam),
                                 "-CaseRoot", str(root), "-OccurrencePlan", "-ReadTransferred"],
                                capture_output=True, timeout=90, cwd=root,
                                env=dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp))
        if result.returncode:
            raise ValueError(result.stderr.decode("utf-8", "replace")[-950:])
        restored = json.loads(result.stdout.decode("utf-8-sig"))
        if restored.keys() != plan.keys():
            raise ValueError("Missing image")
        for key in plan:
            if not all(abs(a-b) <= TOLERANCE for a, b in
                       zip(restored[key], plan[key]["matrix"], strict=True)):
                raise ValueError("Reader returned a different pose")
        if snapshot(source) != job["hashes"] or snapshot(copy) != expected:
            raise ValueError("Source or transferred files changed")
        nodes = 10 if "axisY" in job else 7
        print(f"{version} -> {reader}: {nodes} nodes, {len(plan)} poses, {len(job['hashes'])} source locks, max point error {error:.3g}")


def verify(server, sources, readers):
    identities = set()
    reference = None
    for version, source in sources.items():
        job, plan, error = inspect(source)
        check_sibling_rejections(source / (job["id"] + ".xml"), [k for k in plan if k != "X"], {"X"})
        if job["id"] in identities or job["guid"] in identities:
            raise ValueError("Expected independent outputs")
        identities.update([job["id"], job["guid"]])
        images = {k: v for k, v in job["hashes"].items() if k.endswith(".osd")}
        if reference is not None and images != reference:
            raise ValueError("The two writers produced different OSD bytes")
        reference = images
        for reader, (installation, cam) in readers.items():
            read_copy(server, source, job, plan, error, version, reader, installation, cam)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    for version in ("19", "20"):
        for name in ("source", "installation", "cam"):
            parser.add_argument(name + version, type=Path)
    args = parser.parse_args()
    paths = {k: v.resolve(strict=True) for k, v in vars(args).items()}
    versions = ("19", "20")
    verify(paths["server"], {v: paths["source"+v] for v in versions},
           {v: (paths["installation"+v], paths["cam"+v]) for v in versions})
