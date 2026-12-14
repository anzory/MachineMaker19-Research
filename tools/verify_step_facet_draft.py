"""Check a pinned synthetic STEP facet result on three nodes in a new MachineCore collection."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from verify_base_points import saved_points, static_chains
from verify_step_facet_images_mcp import check_images, create
from verify_step_facets_mcp import inspect, synthetic_distinct
from verify_step_import_mcp import stdio_session


def verify(server, installation, cam, root):
    work = root / "input"
    temp = root / "temp"
    work.mkdir()
    temp.mkdir()
    raw, expected = synthetic_distinct(1, "mm")
    digest = sha256(raw).hexdigest()
    if digest != "006edad1a086443c8f3d8beaaafaa94179ff38bb3ccbf4635ecda5735ff142b5":
        raise ValueError("Unexpected STEP fixture")
    source = work / "synthetic.step"
    source.write_bytes(raw)
    targets = {(68,): "Z", (73,): "X", (186,): "ProbeChild"}
    vertices = {}
    with stdio_session(server, installation, work, temp) as send:
        parts = inspect(send, source, digest, 1, expected, None)
        report = create(send, dict(path=str(source), sourceSha256=digest))
        directory = check_images(report, temp, digest, 1, expected)
        for part, image in zip(parts, report["images"], strict=True):
            name = targets[tuple(part["path"])]
            vertices[name] = [tuple(p) for t in part["triangles"] for p in t["points"]]
            data = bytearray((directory / image["file"]).read_bytes())
            # Only the local translation changes. Both Z and its Fixed child
            # inherit the template's +400 mm exactly once.
            if name != "X":
                struct.pack_into("<d", data, 106 + 14 * 8, -400.0)
            (work / f"{name}.osd").write_bytes(data)
    if directory.exists():
        raise ValueError("Temporary OSD batch survived EOF")
    if source.read_bytes() != raw:
        raise ValueError("Source changed")

    probe = Path(__file__).with_name("Probe-FixedImages.ps1").resolve()
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-File", probe, "-MachineMaker", installation, "-CamExe", cam,
         "-Server", server, "-CaseRoot", work, "-CollisionPairProbe", "-FacetImages"],
        cwd=work, env=dict(os.environ, TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp)),
        text=True, stdout=subprocess.PIPE, timeout=60, check=True)
    report = json.loads(result.stdout.strip().splitlines()[-1])
    if report != dict(nodes=6, pairsBeforeExplicitLoad=0, pairs=1, first="AxisZ", second="AxisX",
                      withChildren=False, simulated=False):
        raise ValueError("Unexpected restored pair")
    xml, = work.glob("pair-*/MM09Pair.xml")
    machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    chains = static_chains(machine)
    child, = machine.findall(".//SCType[@ID='AxisZ']/SCType[@Type='TMachineAxis']")
    if child.find("Matrix") is not None:
        raise ValueError("Unexpected fixed translation")
    for name, points in vertices.items():
        data = (xml.parent / "Images" / f"{name}.osd").read_bytes()
        if data != (work / f"{name}.osd").read_bytes():
            raise ValueError("OSD changed")
        chain = chains["Z" if name == "ProbeChild" else name]
        if saved_points(data, chain) != points:
            raise ValueError(f"{name}: unexpected coordinates in Base")
    print("Three pinned OSD files, 108 Base coordinates, two nodes and one Fixed child verified", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("machine_maker", type=Path)
    parser.add_argument("cam", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm09-pinned-facets-") as directory:
        verify(args.server.resolve(strict=True), args.machine_maker.resolve(strict=True),
               args.cam.resolve(strict=True), Path(directory).resolve())
